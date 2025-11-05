import streamlit as st
import sqlite3 # Mantemos para 'sqlite3.Error'
import pandas as pd
from datetime import datetime, timedelta
import calendar
import locale
import matplotlib.pyplot as plt
import os
import zipfile
import glob
from passlib.context import CryptContext
import random
import psycopg2 # Driver para PostgreSQL
import psycopg2.extras # Para 'DictCursor'
import shutil # Para limpar pastas temporárias do zip

# --- Nomes dos arquivos de dados ---
ARQUIVO_SCRIPT = os.path.basename(__file__)
PASTA_TEMP_EXPORT = "temp_export" # Novo: Para exportação .zip

# --- Configuração de Segurança (Multiusuário) ---
pwd_context = CryptContext(schemes=["sha256_crypt"], deprecated="auto")

# --- Configuração do Locale (para nomes de meses) ---
try:
    locale.setlocale(locale.LC_TIME, 'pt_BR.UTF-8')
except locale.Error:
    pass

MESES_BR = ["Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
            "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro"]


# --- Funções Auxiliares de Formatação ---
def formatar_brl(valor, para_tabela=False):
    valor = float(valor) if valor is not None else 0.0
    if pd.isna(valor): valor = 0.0
    if abs(valor) < 0.005:
        if para_tabela: return ""
        return "R$ 0,00"
    formatado = f"R$ {abs(valor):,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
    if valor < 0:
        formatado = f"-{formatado}"
    return formatado

def formatar_brl_sidebar_html(valor, h_level=3):
    valor = float(valor) if valor is not None else 0.0
    if pd.isna(valor): valor = 0.0
    if abs(valor) < 0.005:
        cor = "#FFFFFF"
    elif valor > 0:
        cor = "#09AB3A"
    else:
        cor = "#FF4B4B"
    formatado = f"R$ {abs(valor):,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
    if valor < 0:
        formatado = f"-{formatado}"
    return f"<h{h_level} style='color: {cor}; margin-top: -10px; margin-bottom: -10px;'>{formatado}</h{h_level}>"

# --- NOVO (Feature 1): Função de formatação com toggle ---
def formatar_brl_sidebar_html_com_toggle(valor, h_level=3):
    """
    Formata o saldo para o sidebar, mas respeita o toggle de visibilidade.
    """
    if st.session_state.get('saldo_visivel', True):
        return formatar_brl_sidebar_html(valor, h_level)
    else:
        return f"<h{h_level} style='color: #808080; margin-top: -10px; margin-bottom: -10px;'>---</h{h_level}>"


def get_random_hex_color():
    return f'#{random.randint(0, 0xFFFFFF):06x}'


# --- Funções de Banco de Dados (Conexão e Leitura) ---

@st.cache_resource
def get_db_connection():
    """
    Cria e armazena em cache a conexão com o banco de dados PostgreSQL.
    """
    try:
        # Usa 'sslmode':'require' para compatibilidade com Neon
        conn = psycopg2.connect(st.secrets["database_url"], cursor_factory=psycopg2.extras.DictCursor, sslmode='require')
        conn.autocommit = True
        return conn
    except Exception as e:
        st.error(f"Erro ao conectar ao banco de dados: {e}")
        st.info("Verifique se você configurou o 'database_url' nos Segredos (Secrets) do seu app no Streamlit Cloud.")
        st.stop()

def get_safe_db_connection():
    """
    Obtém a conexão do cache e verifica se ela ainda está aberta.
    """
    conn = get_db_connection()
    if conn.closed != 0:
        st.cache_resource.clear()
        conn = get_db_connection()
    return conn


# --- Funções de Leitura (Refatoradas com 'autocommit' ou 'with') ---

def get_categorias(conn, user_id, tipo='despesa'):
    with conn.cursor() as cursor:
        if tipo == 'despesa':
            # --- MODIFICADO (Feature 4): Pega a cor ---
            cursor.execute(
                "SELECT id, nome, tipo, orcamento, vencimento, cor FROM categorias_despesa WHERE user_id = %s AND tipo != 'cartao' ORDER BY nome",
                (user_id,))
        else:
            cursor.execute("SELECT id, nome FROM categorias_renda WHERE user_id = %s ORDER BY nome", (user_id,))
        return cursor.fetchall()


def get_config_valor(conn, user_id, chave):
    with conn.cursor() as cursor:
        cursor.execute("SELECT valor_numerico, valor_texto FROM configuracao WHERE user_id = %s AND chave = %s",
                       (user_id, chave))
        val = cursor.fetchone()
        if val:
            return val['valor_numerico'] if val['valor_numerico'] is not None else val['valor_texto']
        return None


def calcular_saldos_cartao(conn, user_id):
    limite_total = get_config_valor(conn, user_id, "cartao_limite_total") or 0
    with conn.cursor() as cursor:
        cursor.execute(
            "SELECT SUM(valor_total - valor_pago) as fatura FROM log_cartao WHERE user_id = %s AND valor_total > valor_pago",
            (user_id,))
        resultado = cursor.fetchone()
    
    fatura_aberta = resultado['fatura'] if resultado and resultado['fatura'] is not None else 0
    limite_disponivel = float(limite_total) - float(fatura_aberta)
    return float(limite_total), float(fatura_aberta), float(limite_disponivel)


def get_primeiro_dia_mes(ano, mes_num):
    try:
        return datetime(ano, mes_num, 1)
    except Exception:
        return None


def calcular_saldo_buffer(conn, user_id, data_limite=None):
    with conn.cursor() as cursor:
        cursor.execute("SELECT valor_numerico FROM configuracao WHERE user_id = %s AND chave = 'buffer_inicial'", (user_id,))
        saldo_inicial_row = cursor.fetchone()
        saldo = float(saldo_inicial_row['valor_numerico']) if saldo_inicial_row else 0.0

        query_rendas = "SELECT SUM(valor) as total FROM log_buffer WHERE user_id = %s AND tipo = 'renda'"
        params_rendas = [user_id]
        if data_limite:
            query_rendas += " AND data < %s"
            params_rendas.append(data_limite.strftime('%Y-%m-%d'))
        cursor.execute(query_rendas, tuple(params_rendas))
        total_rendas = float(cursor.fetchone()['total'] or 0.0)

        query_despesas = "SELECT SUM(valor) as total FROM log_buffer WHERE user_id = %s AND tipo = 'despesa'"
        params_despesas = [user_id]
        if data_limite:
            query_despesas += " AND data < %s"
            params_despesas.append(data_limite.strftime('%Y-%m-%d'))
        cursor.execute(query_despesas, tuple(params_despesas))
        total_despesas = float(cursor.fetchone()['total'] or 0.0)

    return saldo + total_rendas - total_despesas


def calcular_saldo_reserva(conn, user_id, data_limite=None):
    with conn.cursor() as cursor:
        query = "SELECT SUM(valor_liquido) as total FROM log_reserva WHERE user_id = %s"
        params = [user_id]
        if data_limite:
            query_data_str = data_limite.strftime('%Y-%m-%d %H:%M:%S')
            query += f" AND data < %s"
            params.append(query_data_str)
        cursor.execute(query, tuple(params))
        total_reserva = float(cursor.fetchone()['total'] or 0.0)
    return total_reserva


def calcular_juros_mes(conn, user_id, primeiro_dia_mes, ultimo_dia_mes):
    with conn.cursor() as cursor:
        juros = 0
        query = "SELECT SUM(valor_liquido) as total FROM log_reserva WHERE user_id = %s AND tipo = 'Juros' AND data >= %s AND data <= %s"
        cursor.execute(query, (user_id, primeiro_dia_mes.strftime('%Y-%m-%d %H:%M:%S'),
                               ultimo_dia_mes.strftime('%Y-%m-%d %H:%M:%S')))
        juros = float(cursor.fetchone()['total'] or 0.0)
    return juros


def get_valor_gasto_sql(conn, user_id, data_inicio, data_fim):
    with conn.cursor() as cursor:
        query = "SELECT SUM(valor) as total FROM log_buffer WHERE user_id = %s AND tipo = 'despesa' AND data >= %s AND data < %s"
        cursor.execute(query, (user_id, data_inicio.strftime('%Y-%m-%d'), data_fim.strftime('%Y-%m-%d')))
        total = float(cursor.fetchone()['total'] or 0.0)
    return total


# --- Funções de Banco de Dados (Escrita - com user_id) ---

def salvar_configuracao_no_db(conn, user_id, chave, valor_numerico=None, valor_texto=None):
    sql = ''' INSERT INTO configuracao(user_id, chave, valor_numerico, valor_texto) VALUES(%s,%s,%s,%s)
              ON CONFLICT (user_id, chave) DO UPDATE SET
              valor_numerico = EXCLUDED.valor_numerico,
              valor_texto = EXCLUDED.valor_texto
          '''
    with conn.cursor() as cursor:
        cursor.execute(sql, (user_id, chave, valor_numerico, valor_texto));


def salvar_transacao_buffer(conn, user_id, data, tipo, categoria_nome, valor):
    with conn.cursor() as cursor:
        cursor.execute("INSERT INTO log_buffer (user_id, data, tipo, categoria_nome, valor) VALUES (%s, %s, %s, %s, %s)",
                       (user_id, data.strftime('%Y-%m-%d'), tipo, categoria_nome, valor))


def salvar_transacao_com_itens(conn, user_id, data, categoria_nome, valor_total, itens_lista):
    conn.autocommit = False 
    try:
        with conn.cursor() as cursor:
            # --- MODIFICADO: Adicionado RETURNING id ---
            cursor.execute("INSERT INTO log_buffer (user_id, data, tipo, categoria_nome, valor) VALUES (%s, %s, %s, %s, %s) RETURNING id",
                           (user_id, data.strftime('%Y-%m-%d'), 'despesa', categoria_nome, valor_total))
            
            id_transacao = cursor.fetchone()['id']
            
            for item in itens_lista:
                cursor.execute(
                    "INSERT INTO log_itens (id_transacao_buffer, user_id, nome_item, quantidade, preco_unitario) VALUES (%s, %s, %s, %s, %s)",
                    (id_transacao, user_id, item['nome_item'], item['quantidade'], item['preco_unitario']))
        
        conn.commit();
        st.success(f"Despesa '{categoria_nome}' (com {len(itens_lista)} itens) salva com sucesso!");
        st.session_state.itens_compra = []
        # --- NOVO (Feature 4): Limpa seleção de categoria ---
        if 'categoria_selecionada' in st.session_state:
            del st.session_state.categoria_selecionada
    except (Exception, psycopg2.Error) as e:
        conn.rollback();
        st.error(f"Erro ao salvar despesa com itens: {e}")
    finally:
        conn.autocommit = True


# --- NOVO (Feature 2): Função para excluir conta ---
def excluir_conta_usuario(conn, user_id, username_confirm):
    """
    Exclui PERMANENTEMENTE todos os dados associados a um user_id.
    Requer confirmação do username. (Adaptado para PostgreSQL)
    """
    conn.autocommit = False # Inicia transação
    try:
        with conn.cursor() as cursor:
            # 1. Verifica se a confirmação do username está correta
            cursor.execute("SELECT username FROM usuarios WHERE id = %s", (user_id,))
            user_db = cursor.fetchone()

            if not user_db or user_db['username'] != username_confirm:
                st.error("Confirmação do nome de usuário falhou. A conta NÃO foi excluída.")
                conn.rollback()
                return False

            tabelas_para_limpar = [
                "configuracao",
                "categorias_despesa",
                "categorias_renda",
                "log_itens", # Filha de log_buffer
                "log_buffer",
                "log_reserva",
                "log_cartao",
                "log_itens_arquivado", # Filha de log_buffer_arquivado
                "log_buffer_arquivado",
                "log_reserva_arquivado",
                "log_cartao_arquivado"
            ]
        
            st.write(f"Iniciando exclusão da conta '{username_confirm}' (ID: {user_id})...")

            # 2. Deleta dados das tabelas filhas (com 'DELETE ... WHERE user_id = %s')
            for tabela in tabelas_para_limpar:
                st.write(f"Limpando {tabela}...")
                cursor.execute(f"DELETE FROM {tabela} WHERE user_id = %s", (user_id,))

            # 3. Deleta o próprio usuário
            st.write("Limpando registro de usuário...")
            cursor.execute("DELETE FROM usuarios WHERE id = %s", (user_id,))

        conn.commit() # Efetiva a transação
        st.success("Conta e todos os dados associados foram excluídos permanentemente.")
        return True

    except (Exception, psycopg2.Error) as e:
        conn.rollback()
        st.error(f"Erro fatal durante a exclusão da conta: {e}")
        st.warning("A operação foi revertida. Seus dados estão seguros.")
        return False
    finally:
        conn.autocommit = True # Restaura o autocommit


# --- Funções de Autenticação (V6.2+) ---
def verificar_senha(senha_digitada, hash_armazenado):
    return pwd_context.verify(senha_digitada, hash_armazenado)

def criar_hash_senha(senha):
    return pwd_context.hash(senha)

def registrar_usuario(conn, username, password):
    if not username or not password:
        st.error("Usuário e senha não podem estar em branco.");
        return False
    
    if len(password.encode('utf-8')) > 1000:
         st.error("Erro: A senha é muito longa.")
         return False

    password_hash = criar_hash_senha(password)
    try:
        with conn.cursor() as cursor:
            cursor.execute("INSERT INTO usuarios (username, password_hash, primeiro_login) VALUES (%s, %s, %s)",
                           (username, password_hash, 1));
        return True
    except (Exception, psycopg2.Error) as e:
        if "unique constraint" in str(e).lower() or "duplicate key" in str(e).lower():
            st.error(f"Erro: O nome de usuário '{username}' já existe. Tente outro.");
        else:
            st.error(f"Erro ao registrar: {e}"); 
        return False


def autenticar_usuario(conn, username, password):
    with conn.cursor() as cursor:
        cursor.execute("SELECT * FROM usuarios WHERE username = %s", (username,));
        user = cursor.fetchone()
    if user and verificar_senha(password, user['password_hash']):
        return dict(user)
    return None


# --- Inicialização do Estado da Sessão (Session State) ---
if 'logged_in' not in st.session_state:
    st.session_state.logged_in = False;
    st.session_state.user_id = None;
    st.session_state.username = None;
    st.session_state.primeiro_login = 0
if 'itens_compra' not in st.session_state:
    st.session_state.itens_compra = []
# --- NOVO (Feature 1): Adiciona estado de visibilidade ---
if 'saldo_visivel' not in st.session_state:
    st.session_state.saldo_visivel = True
# --- NOVO (Feature 4): Para seleção de categoria ---
if 'categoria_selecionada' not in st.session_state:
    st.session_state.categoria_selecionada = None


# --- Página de Setup de Primeira Vez (Wizard - V6.2) ---
def pagina_setup_inicial(conn, user_id):
    st.title(f"Bem-vindo, {st.session_state.username}!");
    st.header("Configuração Inicial (Primeiros Passos)");
    st.warning("Como este é seu primeiro login, precisamos configurar sua conta.")
    with st.form(key="form_setup_inicial"):
        # ... (inputs - sem alteração) ...
        st.subheader("1. Saldos Iniciais");
        valor_buffer = st.number_input("Qual é o seu SALDO ATUAL (Buffer)? (Ex: conta corrente)", min_value=0.0,
                                       format="%.2f");
        valor_reserva = st.number_input("Quanto você tem GUARDADO em investimentos (Reserva)?", min_value=0.0,
                                        format="%.2f")
        st.subheader("2. Categorias de Despesa");
        st.write("Adicione suas categorias de despesa (ex: Mercado, Lazer, Condomínio).");
        despesas_input = st.text_area("Categorias de Despesa (uma por linha)", "Mercado\nFarmácia\nLazer\nCondomínio")
        st.subheader("3. Categorias de Renda");
        st.write("Adicione suas fontes de renda (ex: Salário, Aluguel Vaga, Ajuda Extra).");
        rendas_input = st.text_area("Categorias de Renda (uma por linha)", "Salário\nAluguel Vaga")
        st.subheader("4. Cartão de Crédito (Principal)");
        nome_cartao = st.text_input("Nome da Categoria (ex: Cartão de Crédito, NuBank, etc.)", "Cartão de Crédito");
        lim_total = st.number_input("Qual o seu Limite TOTAL de crédito?", min_value=0.0, format="%.2f", value=1000.0)
        lim_disp = st.number_input("Qual o seu Limite DISPONÍVEL ATUAL?", format="%.2f", value=lim_total,
                                   help="Digite um valor negativo se o limite estiver estourado.")
        dia_fech = st.number_input("Qual o Dia de FECHAMENTO da fatura? (ex: 2)", min_value=1, max_value=31, value=2)
        dia_venc = st.number_input("Qual o Dia de VENCIMENTO da fatura? (ex: 10)", min_value=1, max_value=31, value=10)
        
        submit_setup = st.form_submit_button("Salvar Configuração e Começar!")
        
        if submit_setup:
            conn.autocommit = False
            try:
                with conn.cursor() as cursor:
                    # Funções 'salvar_configuracao_no_db' já lidam com 'with cursor'
                    # Mas como estamos numa transação maior, passamos o cursor
                    salvar_configuracao_no_db(conn, user_id, "buffer_inicial", valor_numerico=valor_buffer);
                    salvar_configuracao_no_db(conn, user_id, "reserva_inicial", valor_numerico=valor_reserva)
                    
                    if valor_reserva > 0:
                        data_log = datetime.now().strftime('%Y-%m-%d %H:%M:%S');
                        cursor.execute(
                            "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (user_id, data_log, 'Aporte', 'Saldo Inicial', valor_reserva, valor_reserva, 0))
                    
                    for nome in despesas_input.splitlines():
                        if nome.strip():
                            cor_aleatoria = get_random_hex_color() 
                            cursor.execute(
                                "INSERT INTO categorias_despesa (user_id, nome, tipo, orcamento, vencimento, cor) VALUES (%s, %s, %s, %s, %s, %s)",
                                (user_id, nome.strip(), 'variavel', 0, 0, cor_aleatoria))
                    
                    for nome in rendas_input.splitlines():
                        if nome.strip():
                            cursor.execute("INSERT INTO categorias_renda (user_id, nome) VALUES (%s, %s)",
                                           (user_id, nome.strip()))
                    
                    salvar_configuracao_no_db(conn, user_id, "cartao_limite_total", valor_numerico=lim_total);
                    salvar_configuracao_no_db(conn, user_id, "cartao_dia_fechamento", valor_numerico=dia_fech);
                    salvar_configuracao_no_db(conn, user_id, "cartao_dia_vencimento", valor_numerico=dia_venc)
                    
                    cursor.execute(
                        "INSERT INTO categorias_despesa (user_id, nome, tipo, orcamento, vencimento, cor) VALUES (%s, %s, %s, %s, %s, %s)",
                        (user_id, nome_cartao, 'cartao', 0, dia_venc, '#808080'))
                    
                    divida_inicial = lim_total - lim_disp
                    if divida_inicial > 0.005:
                        cursor.execute(
                            "INSERT INTO log_cartao (user_id, data, nome, valor_total, parcelas_total, valor_parcela, valor_pago) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (user_id, datetime.now().strftime('%Y-%m-%d'), "Dívida Inicial", divida_inicial, 1,
                             divida_inicial, 0))
                    
                    cursor.execute("UPDATE usuarios SET primeiro_login = 0 WHERE id = %s", (user_id,))
                
                conn.commit();
                
                st.success("Configuração salva! O aplicativo será recarregado.");
                st.session_state.primeiro_login = 0;
                st.rerun()
            except (Exception, psycopg2.Error) as e:
                conn.rollback(); 
                st.error(f"Erro ao salvar configuração: {e}")
            finally:
                conn.autocommit = True # Restaura


# --- Página 1: Lançamentos Diários ---
def pagina_lancamentos(conn, user_id):
    st.title("💸 Lançamentos Diários")
    st.write("Registre suas despesas (saídas do Buffer) e rendas (entradas no Buffer).")
    
    saldo_buffer_atual = calcular_saldo_buffer(conn, user_id)
    
    # --- MODIFICADO (Feature 1): Oculta saldo se necessário ---
    visivel = st.session_state.get('saldo_visivel', True)
    if visivel:
        st.markdown(f"Saldo atual do Buffer: **{formatar_brl(saldo_buffer_atual)}**")
    else:
        st.markdown(f"Saldo atual do Buffer: **---**")
    # --- FIM DA ALTERAÇÃO ---

    col1, col2 = st.columns(2)
    with col1:
        st.subheader("Registrar Despesa");
        categorias_despesa_db = get_categorias(conn, user_id, tipo='despesa')
        if not categorias_despesa_db: st.error(
            "Nenhuma categoria de despesa encontrada. Vá em 'Configurações' para adicionar."); return
        
        mapa_categorias_despesa = {cat['nome']: {'tipo': cat['tipo'], 'cor': cat['cor']} for cat in categorias_despesa_db}

        # --- NOVO (Feature 4): Seletor de Categoria Colorido ---
        st.write("**Categoria da Despesa**")
        
        # Prepara o DataFrame para o seletor
        df_cat_despesa = pd.DataFrame(categorias_despesa_db)
        df_cat_despesa_display = df_cat_despesa[['nome', 'cor']]

        # Função para aplicar cor
        def aplicar_cor(s):
            return [f'color: {cor}' for cor in s]

        # Estiliza o DataFrame
        styled_df = df_cat_despesa_display.style.apply(aplicar_cor, subset=['nome'])
        
        # Determina a linha pré-selecionada
        pre_selecao = []
        if st.session_state.categoria_selecionada:
            try:
                idx = df_cat_despesa_display[df_cat_despesa_display['nome'] == st.session_state.categoria_selecionada].index[0]
                pre_selecao = [int(idx)]
            except IndexError:
                st.session_state.categoria_selecionada = None # Reseta se a categoria não existe mais

        # Mostra o seletor (DataFrame)
        selection = st.dataframe(
            styled_df,
            on_select="rerun",
            selection_mode="single-row",
            hide_index=True,
            use_container_width=True,
            column_config={"cor": None}, # Oculta a coluna 'cor'
            selection=pre_selecao
        )

        categoria_despesa = None
        tipo_selecionado = 'fixo'
        cor_selecionada = '#FFFFFF'

        # Processa a seleção
        if selection.selection['rows']:
            selected_index = selection.selection['rows'][0]
            categoria_despesa = df_cat_despesa.iloc[selected_index]['nome']
            st.session_state.categoria_selecionada = categoria_despesa
        
        if st.session_state.categoria_selecionada:
            categoria_despesa = st.session_state.categoria_selecionada
            tipo_selecionado = mapa_categorias_despesa[categoria_despesa]['tipo']
            cor_selecionada = mapa_categorias_despesa[categoria_despesa]['cor']
            st.markdown(f"Selecionado: <strong style='color:{cor_selecionada};'>{categoria_despesa}</strong> (Tipo: {tipo_selecionado})", unsafe_allow_html=True)
        else:
            st.info("Selecione uma categoria na tabela acima para continuar.")
        
        data_despesa = st.date_input("Data da Despesa", datetime.now(), key="data_despesa");
        
        # --- FIM (Feature 4) ---

        if not categoria_despesa:
            st.stop() # Impede a renderização do restante se nada estiver selecionado

        if tipo_selecionado == 'fixo':
            st.session_state.itens_compra = []
            valor_fixo = st.number_input("Valor da Despesa", min_value=0.01, format="%.2f", key="despesa_fixa_valor")
            if st.button("Salvar Despesa Fixa"):
                if valor_fixo > saldo_buffer_atual:
                    deficit = valor_fixo - saldo_buffer_atual; st.error(
                        f"Saldo insuficiente! Você precisa de mais {formatar_brl(deficit)}. Vá para 'Gerenciar Reserva' e faça um resgate.")
                else:
                    try:
                        salvar_transacao_buffer(conn, user_id, data_despesa, 'despesa', categoria_despesa, valor_fixo)
                        st.success(f"Despesa '{categoria_despesa}' ({formatar_brl(-valor_fixo)}) salva!"); 
                        # --- NOVO (Feature 4): Limpa seleção ---
                        if 'categoria_selecionada' in st.session_state:
                            del st.session_state.categoria_selecionada
                        st.rerun()
                    except (Exception, psycopg2.Error) as e:
                        st.error(f"Erro ao salvar: {e}")
        else: # tipo_selecionado == 'variavel'
            valor_total_nota = st.number_input("Valor TOTAL da Nota Fiscal", min_value=0.01, format="%.2f",
                                               key="despesa_var_total");
            st.markdown("---");
            st.write("**Itens da Compra (Opcional)**")
            with st.form(key="form_item"):
                form_col1, form_col2, form_col3 = st.columns([2, 1, 1])
                with form_col1: nome_item = st.text_input("Nome do Item")
                with form_col2: qtd_item = st.number_input("Qtd", min_value=0.01, value=1.0, format="%.2f")
                with form_col3: preco_unit_item = st.number_input("Preço Unit.", min_value=0.01, format="%.2f")
                submitted = st.form_submit_button("Adicionar Item")
                if submitted and nome_item:
                    st.session_state.itens_compra.append(
                        {"nome_item": nome_item, "quantidade": qtd_item, "preco_unitario": preco_unit_item,
                         "subtotal": qtd_item * preco_unit_item})
            if st.session_state.itens_compra:
                df_itens = pd.DataFrame(st.session_state.itens_compra);
                st.dataframe(df_itens, use_container_width=True)
                soma_itens = df_itens['subtotal'].sum();
                st.write(f"Soma dos Itens: {formatar_brl(soma_itens)}")
                diferenca = valor_total_nota - soma_itens
                if abs(diferenca) > 0.01: st.warning(
                    f"Aviso: Diferença de {formatar_brl(diferenca)} entre o total da nota e a soma dos itens.")
            if st.button("Salvar Despesa com Itens"):
                if valor_total_nota <= 0:
                    st.error("Por favor, insira o Valor TOTAL da Nota Fiscal.")
                elif valor_total_nota > saldo_buffer_atual:
                    deficit = valor_total_nota - saldo_buffer_atual;
                    st.error(
                        f"Saldo insuficiente! Você precisa de mais {formatar_brl(deficit)}. Vá para 'Gerenciar Reserva' e faça um resgate.")
                else:
                    salvar_transacao_com_itens(conn, user_id, data_despesa, categoria_despesa, valor_total_nota,
                                               st.session_state.itens_compra); 
                    st.rerun()
    with col2:
        st.subheader("Registrar Renda");
        categorias_renda_db = get_categorias(conn, user_id, tipo='renda')
        if not categorias_renda_db: st.error(
            "Nenhuma categoria de renda encontrada. Vá em 'Configurações' para adicionar."); return
        
        lista_nomes_renda = [cat['nome'] for cat in categorias_renda_db]
        # (Seletor de Renda mantido como selectbox por não ter cor)
        categoria_renda = st.selectbox("Categoria da Renda", options=lista_nomes_renda); 
        data_renda = st.date_input("Data da Renda", datetime.now(), key="data_renda");
        valor_renda = st.number_input("Valor da Renda", min_value=0.01, format="%.2f", key="renda_valor")
        
        if st.button("Salvar Renda"):
            try:
                salvar_transacao_buffer(conn, user_id, data_renda, 'renda', categoria_renda, valor_renda)
                st.success(f"Renda '{categoria_renda}' ({formatar_brl(valor_renda)}) salva!"); 
                st.rerun()
            except (Exception, psycopg2.Error) as e:
                st.error(f"Erro ao salvar: {e}")


# --- Página 2: Gerenciar Cartão de Crédito ---
def pagina_cartao_credito(conn, user_id):
    st.title("💳 Gerenciar Cartão de Crédito");
    
    limite_total, fatura_aberta, limite_disponivel = calcular_saldos_cartao(conn, user_id)
    
    st.subheader("Resumo do Cartão");
    col1, col2, col3 = st.columns(3)
    
    # --- MODIFICADO (Feature 1): Oculta saldos se necessário ---
    visivel = st.session_state.get('saldo_visivel', True)

    col1.metric("Limite Total", formatar_brl(limite_total) if visivel else "---")
    col2.metric("Limite Disponível",
                formatar_brl(limite_disponivel) if visivel else "---",
                delta=(formatar_brl(limite_disponivel - float(limite_total)) if visivel else None),
                delta_color=(
                    "off" if limite_disponivel == float(limite_total) else "normal" if limite_disponivel > 0 else "inverse"))
    col3.metric("Fatura Aberta (Dívida)",
                formatar_brl(-fatura_aberta) if visivel else "---",
                delta_color="inverse" if fatura_aberta > 0 else "off")
    # --- FIM DA ALTERAÇÃO ---
    
    st.markdown("---")

    tab1, tab2, tab3 = st.tabs(["Lançar Nova Compra", "Pagar Fatura", "Atualizar Limite"])
    with tab1:
        st.subheader("Lançar Nova Compra")
        with st.form(key="form_nova_compra"):
            nome_compra = st.text_input("Nome do item/compra");
            valor_total = st.number_input("Valor TOTAL da compra", min_value=0.01, format="%.2f");
            num_parcelas = st.number_input("Número de parcelas (1 para 'à vista')", min_value=1, value=1, step=1);
            data_compra = st.date_input("Data da Compra", datetime.now());
            aviso_limite = False
            # --- MODIFICADO (Feature 1): Oculta saldo ---
            if valor_total > limite_disponivel: st.warning(
                f"Atenção: Esta compra vai estourar seu limite! (Disponível: {formatar_brl(limite_disponivel) if visivel else '---'})"); aviso_limite = st.checkbox(
                "Estou ciente e desejo continuar (overlimit)")
            submit_compra = st.form_submit_button("Salvar Nova Compra")
            if submit_compra:
                if not nome_compra or valor_total <= 0:
                    st.error("Por favor, preencha o nome e o valor da compra.")
                elif valor_total > limite_disponivel and not aviso_limite:
                    st.error("A compra excede seu limite. Marque a caixa 'Estou ciente' para continuar.")
                else:
                    valor_parcela = valor_total / num_parcelas
                    try:
                        with conn.cursor() as cursor:
                            cursor.execute(
                                "INSERT INTO log_cartao (user_id, data, nome, valor_total, parcelas_total, valor_parcela, valor_pago) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                (user_id, data_compra.strftime('%Y-%m-%d'), nome_compra, valor_total, num_parcelas,
                                 valor_parcela, 0));
                        st.success(
                            f"Compra '{nome_compra}' ({num_parcelas}x de {formatar_brl(valor_parcela)}) registrada!");
                        st.rerun()
                    except (Exception, psycopg2.Error) as e:
                        st.error(f"Erro ao salvar a compra: {e}")
    with tab2:
        st.subheader("Pagar a Fatura (Saída do Buffer)");
        st.write(
            "Esta ação registra uma *despesa* no seu Buffer e *amortiza* sua dívida no cartão, restaurando seu limite.")
        with st.form(key="form_pagar_fatura"):
            valor_pago = st.number_input("Valor TOTAL pago da fatura", min_value=0.01, format="%.2f");
            data_pagamento = st.date_input("Data do Pagamento", datetime.now());
            submit_pagamento = st.form_submit_button("Registrar Pagamento")
            if submit_pagamento:
                conn.autocommit = False
                try:
                    with conn.cursor() as cursor:
                        cursor.execute("SELECT nome FROM categorias_despesa WHERE user_id = %s AND tipo = 'cartao' LIMIT 1",
                                       (user_id,));
                        cat_cartao = cursor.fetchone();
                        nome_cat_cartao = cat_cartao['nome'] if cat_cartao else "Pagamento Fatura Cartão"
                        
                        # Função 'salvar_transacao_buffer' usa seu próprio 'with cursor', mas ok
                        salvar_transacao_buffer(conn, user_id, data_pagamento, 'despesa', nome_cat_cartao, valor_pago)
                        
                        valor_a_amortizar = valor_pago;
                        compras_para_atualizar = [];
                        cursor.execute(
                            "SELECT * FROM log_cartao WHERE user_id = %s AND valor_total > valor_pago ORDER BY id ASC",
                            (user_id,));
                        compras_abertas = cursor.fetchall()
                        for compra in compras_abertas:
                            if valor_a_amortizar <= 0: break
                            compra_dict = dict(compra);
                            valor_devido_compra = float(compra_dict["valor_total"]) - float(compra_dict["valor_pago"]);
                            pagamento_nesta_compra = min(valor_a_amortizar, valor_devido_compra);
                            compra_dict["valor_pago"] = float(compra_dict["valor_pago"]) + pagamento_nesta_compra;
                            valor_a_amortizar -= pagamento_nesta_compra;
                            compras_para_atualizar.append(compra_dict);
                            st.info(f"Amortizado {formatar_brl(pagamento_nesta_compra)} da compra '{compra_dict['nome']}'")
                        
                        for compra_att in compras_para_atualizar: 
                            cursor.execute(
                                "UPDATE log_cartao SET valor_pago = %s WHERE id = %s AND user_id = %s",
                                (compra_att["valor_pago"], compra_att["id"], user_id))
                    
                    conn.commit();
                    st.success(f"Pagamento de {formatar_brl(valor_pago)} registrado com sucesso!");
                    if valor_a_amortizar > 0: st.warning(
                        f"Aviso: Você pagou {formatar_brl(valor_a_amortizar)} a mais do que sua dívida registrada.")
                    st.rerun()
                except (Exception, psycopg2.Error) as e:
                    conn.rollback(); 
                    st.error(f"Erro ao processar pagamento: {e}")
                finally:
                    conn.autocommit = True
    with tab3:
        st.subheader("Atualizar Limite Total");
        # --- MODIFICADO (Feature 1): Oculta saldo ---
        st.write(f"Seu limite total atual no registro é: **{formatar_brl(limite_total) if visivel else '---'}**")
        with st.form(key="form_atualizar_limite"):
            novo_limite = st.number_input("Qual o NOVO Limite Total do seu cartão?", min_value=0.0, format="%.2f",
                                          value=float(limite_total));
            submit_limite = st.form_submit_button("Salvar Novo Limite")
            if submit_limite:
                try:
                    salvar_configuracao_no_db(conn, user_id, "cartao_limite_total",
                                              valor_numerico=novo_limite); 
                    st.success(f"Limite total atualizado para {formatar_brl(novo_limite)}!"); 
                    st.rerun()
                except (Exception, psycopg2.Error) as e:
                    st.error(f"Erro ao atualizar limite: {e}")
    st.markdown("---");
    st.subheader("Dívidas Atuais no Cartão (Compras em Aberto)");
    compras_ativas = []
    with conn.cursor() as cursor:
        cursor.execute("SELECT * FROM log_cartao WHERE user_id = %s AND valor_total > valor_pago", (user_id,))
        for compra in cursor.fetchall():
            valor_restante = float(compra["valor_total"]) - float(compra["valor_pago"])
            if valor_restante > 0.01:
                compras_ativas.append(
                    {"Data": compra["data"], "Compra": compra["nome"], "Valor Total": float(compra["valor_total"]),
                     "Valor Pago": float(compra["valor_pago"]), "Valor Restante": valor_restante,
                     "Parcelas": f"{compra['parcelas_total']}x de {float(compra['valor_parcela']):.2f}"})
    if compras_ativas:
        df_cartao = pd.DataFrame(compras_ativas);
        
        # --- MODIFICADO (Feature 1): Formata BRL apenas se visível ---
        if visivel:
            df_cartao_display = df_cartao.style.format({
                "Valor Total": formatar_brl,
                "Valor Pago": formatar_brl,
                "Valor Restante": formatar_brl
            })
            st.dataframe(df_cartao_display, use_container_width=True)
        else:
            df_cartao_display = df_cartao.copy()
            for col in ["Valor Total", "Valor Pago", "Valor Restante"]:
                df_cartao_display[col] = "---"
            st.dataframe(df_cartao_display, use_container_width=True)
        # --- FIM DA ALTERAÇÃO ---
            
    else:
        st.info("Nenhuma compra em aberto registrada. Você está em dia!")


# --- Página 3: Gerenciar Reserva ---
def pagina_reserva(conn, user_id):
    st.title("📈 Gerenciar Reserva (Investimento)");
    
    saldo_reserva_atual = calcular_saldo_reserva(conn, user_id);
    
    st.subheader("Resumo da Reserva")
    
    # --- MODIFICADO (Feature 1): Oculta saldo se necessário ---
    visivel = st.session_state.get('saldo_visivel', True)
    if visivel:
        st.markdown(f"Saldo Atual da Reserva (Estimado): **{formatar_brl(saldo_reserva_atual)}**");
    else:
        st.markdown(f"Saldo Atual da Reserva (Estimado): **---**");
    # --- FIM DA ALTERAÇÃO ---
    
    st.markdown("---")

    tab1, tab2, tab3 = st.tabs(["Aporte (Buffer -> Reserva)", "Resgate (Reserva -> Buffer)", "Lançar Juros"])
    with tab1:
        st.subheader("Aporte (Buffer -> Reserva)");
        saldo_buffer_atual = calcular_saldo_buffer(conn, user_id);
        
        # --- MODIFICADO (Feature 1): Oculta saldo ---
        if visivel:
            st.info(f"Seu saldo atual no Buffer é: {formatar_brl(saldo_buffer_atual)}")
        else:
            st.info(f"Seu saldo atual no Buffer é: ---")
        # --- FIM DA ALTERAÇÃO ---
            
        with st.form(key="form_aporte"):
            valor_aporte = st.number_input("Quanto você quer transferir do Buffer para a Reserva?", min_value=0.01,
                                           format="%.2f");
            data_aporte = st.date_input("Data do Aporte", datetime.now());
            submit_aporte = st.form_submit_button("Fazer Aporte")
            if submit_aporte:
                if valor_aporte > saldo_buffer_atual:
                    st.error(f"Saldo insuficiente! Você só tem {formatar_brl(saldo_buffer_atual)} no Buffer.")
                else:
                    conn.autocommit = False
                    try:
                        salvar_transacao_buffer(conn, user_id, data_aporte, 'despesa', 'Aporte para Reserva', valor_aporte);
                        data_log = data_aporte.strftime('%Y-%m-%d %H:%M:%S');
                        with conn.cursor() as cursor:
                            cursor.execute(
                                "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                (user_id, data_log, 'Aporte', 'Aporte Manual (do Buffer)', valor_aporte, valor_aporte, 0));
                        conn.commit()
                        st.success(f"Aporte de {formatar_brl(valor_aporte)} realizado com sucesso!");
                        st.rerun()
                    except (Exception, psycopg2.Error) as e:
                        conn.rollback(); 
                        st.error(f"Erro ao fazer aporte: {e}")
                    finally:
                        conn.autocommit = True
    with tab2:
        st.subheader("Resgate (Reserva -> Buffer)");
        st.write("Use esta opção para registrar um resgate (manual ou automático) do seu investimento.")
        if saldo_reserva_atual <= 0: 
            st.warning("Você não possui saldo na Reserva para resgatar."); 
        else:
            with st.form(key="form_resgate"):
                valor_bruto_resgate = st.number_input("Qual o valor BRUTO que você resgatou?", min_value=0.01,
                                                    format="%.2f", value=0.01);
                valor_liquido_resgate = st.number_input("Qual o valor LÍQUIDO que caiu na sua conta (após impostos)?",
                                                        min_value=0.01, format="%.2f", value=0.01);
                data_resgate = st.date_input("Data do Resgate", datetime.now());
                submit_resgate = st.form_submit_button("Registrar Resgate")
                if submit_resgate:
                    if valor_bruto_resgate > saldo_reserva_atual:
                        st.error(
                            f"Erro: Você não pode resgatar {formatar_brl(valor_bruto_resgate)}. Seu saldo máximo é {formatar_brl(saldo_reserva_atual)}.")
                    else:
                        impostos_pagos = valor_bruto_resgate - valor_liquido_resgate
                        conn.autocommit = False
                        try:
                            salvar_transacao_buffer(conn, user_id, data_resgate, 'renda', 'Resgate da Reserva',
                                                    valor_liquido_resgate);
                            data_log = data_resgate.strftime('%Y-%m-%d %H:%M:%S');
                            with conn.cursor() as cursor:
                                cursor.execute(
                                    "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                    (user_id, data_log, 'Resgate', 'Resgate para Buffer', -valor_bruto_resgate, -valor_liquido_resgate,
                                    impostos_pagos));
                            conn.commit()
                            st.success(
                                f"Resgate de {formatar_brl(valor_liquido_resgate)} (líquido) registrado com sucesso!");
                            st.rerun()
                        except (Exception, psycopg2.Error) as e:
                            conn.rollback(); 
                            st.error(f"Erro ao registrar resgate: {e}")
                        finally:
                            conn.autocommit = True
    with tab3:
        st.subheader("Lançar Juros (Atualizar Saldo)");
        
        # --- MODIFICADO (Feature 1): Oculta saldo ---
        if visivel:
            st.write(f"O saldo registrado no Diário é: **{formatar_brl(saldo_reserva_atual)}**");
        else:
            st.write(f"O saldo registrado no Diário é: **---**");
        # --- FIM DA ALTERAÇÃO ---
            
        st.write("Abra o app do seu banco e verifique o saldo exato da sua aplicação.")
        if saldo_reserva_atual <= 0: 
            st.warning("Você não possui saldo na Reserva para lançar juros.");
        else:
            with st.form(key="form_juros"):
                saldo_real_banco = st.number_input("Qual o saldo ATUAL da sua reserva no banco?", min_value=0.0,
                                                format="%.2f", value=float(saldo_reserva_atual));
                data_juros = st.date_input("Data da Verificação", datetime.now());
                submit_juros = st.form_submit_button("Lançar Juros")
                if submit_juros:
                    juros = saldo_real_banco - saldo_reserva_atual
                    if juros <= 0:
                        st.warning("O saldo do banco é menor ou igual ao saldo do log. Nenhum juro lançado.")
                    else:
                        try:
                            data_log = data_juros.strftime('%Y-%m-%d %H:%M:%S');
                            with conn.cursor() as cursor:
                                cursor.execute(
                                    "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                    (user_id, data_log, 'Juros', 'Rendimento da Aplicação', juros, juros, 0));
                            st.success(f"Juros de {formatar_brl(juros)} lançados com sucesso!");
                            st.rerun()
                        except (Exception, psycopg2.Error) as e:
                            st.error(f"Erro ao lançar juros: {e}")


# --- INÍCIO DA REFATORAÇÃO (Features 1 e 5) ---
# Funções de geração de dados e figuras movidas para cá

def gerar_dados_relatorio_mensal(conn, user_id, ano_selecionado, mes_selecionado_num, primeiro_dia_mes, ultimo_dia_mes):
    """Gera os DataFrames e totais para o relatório mensal."""
    dados = {}
    dias_cols = [str(d) for d in range(1, calendar.monthrange(ano_selecionado, mes_selecionado_num)[1] + 1)]
    
    with conn.cursor() as cursor:
        cursor.execute("SELECT * FROM categorias_despesa WHERE user_id = %s ORDER BY nome", (user_id,))
        categorias_despesa_db = cursor.fetchall()
        dados['categorias_despesa_db'] = categorias_despesa_db
        
        categorias_index_despesa = [cat['nome'] for cat in categorias_despesa_db]
        df_despesa = pd.DataFrame(index=categorias_index_despesa, columns=dias_cols, data=0.0)
        
        cursor.execute(
            "SELECT data, categoria_nome, valor FROM log_buffer WHERE user_id = %s AND tipo = 'despesa' AND data >= %s AND data <= %s",
            (user_id, primeiro_dia_mes.strftime('%Y-%m-%d'), ultimo_dia_mes.strftime('%Y-%m-%d')))
        despesas_mes = cursor.fetchall()
        for despesa in despesas_mes:
            dia = str(despesa['data'].day)
            if despesa['categoria_nome'] in df_despesa.index and dia in df_despesa.columns: 
                df_despesa.at[despesa['categoria_nome'], dia] += float(despesa['valor'])
        
        dados['df_despesa'] = df_despesa
        dados['total_gasto_mes'] = df_despesa.sum().sum()

        cursor.execute("SELECT * FROM categorias_renda WHERE user_id = %s ORDER BY nome", (user_id,));
        categorias_renda_db = cursor.fetchall();
        categorias_index_renda = [cat['nome'] for cat in categorias_renda_db]
        cursor.execute(
            "SELECT DISTINCT categoria_nome FROM log_buffer WHERE user_id = %s AND tipo = 'renda' AND categoria_nome NOT IN (SELECT nome FROM categorias_renda WHERE user_id = %s)",
            (user_id, user_id));
        rendas_dinamicas = cursor.fetchall()
        for r in rendas_dinamicas:
            if r['categoria_nome'] not in categorias_index_renda: categorias_index_renda.append(r['categoria_nome'])
        
        df_renda = pd.DataFrame(index=categorias_index_renda, columns=dias_cols, data=0.0)
        cursor.execute(
            "SELECT data, categoria_nome, valor FROM log_buffer WHERE user_id = %s AND tipo = 'renda' AND data >= %s AND data <= %s",
            (user_id, primeiro_dia_mes.strftime('%Y-%m-%d'), ultimo_dia_mes.strftime('%Y-%m-%d')));
        rendas_mes = cursor.fetchall()
        for renda in rendas_mes:
            dia = str(renda['data'].day)
            if renda['categoria_nome'] in df_renda.index and dia in df_renda.columns: 
                df_renda.at[renda['categoria_nome'], dia] += float(renda['valor'])
        
        dados['df_renda'] = df_renda
        dados['total_entradas_mes'] = df_renda.sum().sum()

    data_limite_fim_mes = ultimo_dia_mes + timedelta(seconds=1)
    dados['saldo_buffer_inicio_mes'] = calcular_saldo_buffer(conn, user_id, data_limite=primeiro_dia_mes);
    dados['saldo_buffer_fim_mes'] = calcular_saldo_buffer(conn, user_id, data_limite=data_limite_fim_mes)
    dados['saldo_reserva_inicio_mes'] = calcular_saldo_reserva(conn, user_id, data_limite=primeiro_dia_mes);
    dados['saldo_reserva_fim_mes'] = calcular_saldo_reserva(conn, user_id, data_limite=data_limite_fim_mes);
    dados['juros_ganhos_mes'] = calcular_juros_mes(conn, user_id, primeiro_dia_mes, ultimo_dia_mes)
    
    with conn.cursor() as cursor:
        cursor.execute("SELECT data, valor_liquido FROM log_reserva WHERE user_id = %s ORDER BY data ASC", (user_id,))
        dados['log_reserva_raw'] = cursor.fetchall()

    return dados

def gerar_figuras_relatorio_mensal(dados, chave_mes, visivel=True):
    """Gera os gráficos (figuras Matplotlib) para o relatório mensal."""
    figuras = {}
    
    # Gráfico de Resumo
    try:
        labels_colunas = ['Buffer (Início)', 'Buffer (Fim)', 'Despesas (Total)', 'Reserva (Início)', 'Reserva (Fim)', 'Juros (Total)'];
        valores_colunas = [
            dados['saldo_buffer_inicio_mes'], dados['saldo_buffer_fim_mes'], dados['total_gasto_mes'],
            dados['saldo_reserva_inicio_mes'], dados['saldo_reserva_fim_mes'], dados['juros_ganhos_mes']
        ]
        cores_colunas = ['#1E90FF', '#1E90FF', '#FF7F50', '#66CDAA', '#66CDAA', '#FFD700']
        fig_resumo, ax_resumo = plt.subplots(figsize=(10, 5));
        bars = ax_resumo.bar(labels_colunas, valores_colunas, color=cores_colunas);
        ax_resumo.set_title(f'Resumo Financeiro ({chave_mes.replace("_", " ")})', fontsize=16, fontweight='bold', color='#333333');
        ax_resumo.grid(axis='y', linestyle='--', alpha=0.7);
        ax_resumo.set_frame_on(False)
        
        if visivel:
            ax_resumo.set_ylabel('Valor (R$)', fontsize=12, color='#555555');
            max_val_resumo = max(valores_colunas) if max(valores_colunas) > 0 else 1
            for bar in bars: 
                yval = bar.get_height(); 
                ax_resumo.text(bar.get_x() + bar.get_width() / 2.0, yval + (max_val_resumo * 0.01),
                               formatar_brl(yval), va='bottom', ha='center', fontsize=10, fontweight='bold')
        else:
            ax_resumo.set_ylabel('Valor (Oculto)', fontsize=12, color='#555555');
            ax_resumo.set_yticklabels([])
        
        figuras['resumo'] = fig_resumo
    except Exception:
        figuras['resumo'] = None

    # Gráfico de Despesas (Donut)
    try:
        labels_donut = [];
        valores_donut = [];
        cores_donut = [] 
        mapa_cores = {cat['nome']: cat['cor'] for cat in dados['categorias_despesa_db'] if cat['cor']}
        somas_mes_donut = dados['df_despesa'].sum(axis=1).groupby(level=0).sum()

        for categoria, valor in somas_mes_donut.items():
            if valor > 0: 
                labels_donut.append(f"{categoria} ({formatar_brl(valor)})"); 
                valores_donut.append(valor)
                cores_donut.append(mapa_cores.get(categoria, get_random_hex_color()))
        
        if sum(valores_donut) > 0:
            fig_donut, ax_donut = plt.subplots(figsize=(6, 4));
            if visivel:
                wedges, texts, autotexts = ax_donut.pie(valores_donut, autopct='%1.1f%%', startangle=90, pctdistance=0.85, colors=cores_donut)
            else:
                wedges, texts = ax_donut.pie(valores_donut, autopct=None, startangle=90, colors=cores_donut)
            centre_circle = plt.Circle((0, 0), 0.70, fc='white');
            ax_donut.add_artist(centre_circle);
            ax_donut.axis('equal')
            figuras['despesas_donut'] = fig_donut
            figuras['labels_donut'] = labels_donut # Passa os labels para a tabela
        else:
            figuras['despesas_donut'] = None
    except Exception:
        figuras['despesas_donut'] = None

    # Gráfico de Orçamento
    try:
        orcamento_data = []
        somas_mes = dados['df_despesa'].sum(axis=1).groupby(level=0).sum()
        for cat in dados['categorias_despesa_db']:
            if cat["tipo"] == "cartao": continue
            orcamento = float(cat["orcamento"]) if cat["orcamento"] is not None else 0.0
            gasto = float(somas_mes.get(cat['nome'], 0.0))
            if orcamento > 0 or gasto > 0: 
                orcamento_data.append({
                     "Categoria": cat['nome'], "Orçamento": orcamento, "Gasto": gasto, 
                     "Restante": orcamento - gasto, "Cor": cat['cor'] or get_random_hex_color()
                })
        
        if orcamento_data:
            df_orcamento = pd.DataFrame(orcamento_data);
            df_orcamento_agrupado = df_orcamento.groupby("Categoria").agg({
                "Orçamento": "sum", "Gasto": "sum", "Cor": "first"
            }).reset_index()

            fig_orc, ax_orc = plt.subplots(figsize=(6, 4));
            x_pos = range(len(df_orcamento_agrupado['Categoria']));
            width = 0.4
            ax_orc.bar([x - width / 2 for x in x_pos], df_orcamento_agrupado['Orçamento'], width=width, label='Orçamento (Meta)', color='#CCCCCC')
            cores_gasto = [cat['Cor'] for _, cat in df_orcamento_agrupado.iterrows()]
            ax_orc.bar([x + width / 2 for x in x_pos], df_orcamento_agrupado['Gasto'], width=width, label='Gasto Real', color=cores_gasto)
            
            if visivel:
                ax_orc.set_ylabel('Valor (R$)', fontsize=10);
            else:
                ax_orc.set_ylabel('Valor (Oculto)', fontsize=10);
                ax_orc.set_yticklabels([])
                
            ax_orc.set_xticks(x_pos);
            ax_orc.set_xticklabels(df_orcamento_agrupado['Categoria'], rotation=45, ha='right');
            ax_orc.legend();
            ax_orc.grid(axis='y', linestyle='--', alpha=0.7);
            ax_orc.set_frame_on(False);
            plt.tight_layout()
            figuras['orcamento'] = fig_orc
        else:
            figuras['orcamento'] = None
    except Exception:
        figuras['orcamento'] = None
        
    # Gráfico de Evolução da Reserva
    try:
        log_reserva_raw = dados.get('log_reserva_raw', [])
        if not log_reserva_raw:
            figuras['reserva'] = None
        else:
            df_log_reserva = pd.DataFrame([dict(row) for row in log_reserva_raw])
            df_log_reserva['data'] = pd.to_datetime(df_log_reserva['data'])
            df_log_reserva = df_log_reserva.sort_values(by='data')
            df_log_reserva['Saldo Acumulado'] = df_log_reserva['valor_liquido'].cumsum().astype(float)

            fig_reserva, ax_reserva = plt.subplots(figsize=(10, 5))
            ax_reserva.plot(df_log_reserva['data'], df_log_reserva['Saldo Acumulado'], marker='o', linestyle='-', color='#1E90FF')
            ax_reserva.set_title('Evolução da Reserva (Patrimônio)', fontsize=16, fontweight='bold', color='#333333')
            
            if visivel:
                ax_reserva.set_ylabel('Saldo Acumulado (R$)', fontsize=12, color='#555555')
            else:
                ax_reserva.set_ylabel('Saldo Acumulado (Oculto)', fontsize=12, color='#555555')
                ax_reserva.set_yticklabels([])
                
            ax_reserva.set_xlabel('Data', fontsize=12, color='#555555')
            ax_reserva.grid(True, linestyle='--', alpha=0.7)
            ax_reserva.set_frame_on(False)
            figuras['reserva'] = fig_reserva
    except Exception:
        figuras['reserva'] = None

    return figuras

# --- Página 4: Relatório Mensal (Refatorada) ---
def pagina_relatorio_mensal(conn, user_id):
    st.title("📊 Relatório Mensal");
    data_atual = datetime.now()
    
    # Seletores movidos para o sidebar
    ano_selecionado = st.sidebar.number_input("Ano (Mensal)", min_value=2020, max_value=data_atual.year + 5,
                                              value=data_atual.year, key="mensal_ano")
    mes_selecionado_nome = st.sidebar.selectbox("Mês (Mensal)", options=MESES_BR, index=data_atual.month - 1, key="mensal_mes")
    mes_selecionado_num = MESES_BR.index(mes_selecionado_nome) + 1
    
    chave_mes = f"{mes_selecionado_nome}_{ano_selecionado}";
    st.header(f"Exibindo relatórios para: {chave_mes.replace('_', ' ')}")

    visivel = st.session_state.get('saldo_visivel', True)

    try:
        primeiro_dia_mes = datetime(ano_selecionado, mes_selecionado_num, 1);
        ultimo_dia_mes = (primeiro_dia_mes.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(seconds=1);
    except Exception as e:
        st.error(f"Erro ao calcular datas: {e}"); return

    # 1. Gerar Dados
    try:
        dados = gerar_dados_relatorio_mensal(conn, user_id, ano_selecionado, mes_selecionado_num, primeiro_dia_mes, ultimo_dia_mes)
    except Exception as e:
        st.error(f"Erro ao gerar dados do relatório: {e}")
        st.exception(e)
        return

    # 2. Gerar Figuras
    try:
        figuras = gerar_figuras_relatorio_mensal(dados, chave_mes, visivel)
    except Exception as e:
        st.error(f"Erro ao gerar gráficos do relatório: {e}")
        st.exception(e)
        return

    # 3. Exibir Tabelas
    with st.expander("Tabela de Despesas do Mês (Grade Diária)"):
        if visivel:
            df_despesa_formatado = dados['df_despesa'].map(lambda x: formatar_brl(x, para_tabela=True));
        else:
            df_despesa_formatado = dados['df_despesa'].map(lambda x: "---" if x > 0 else "")
        st.dataframe(df_despesa_formatado, use_container_width=True)

    with st.expander("Tabela de Entradas do Mês (Grade Diária)"):
        if visivel:
            df_renda_formatado = dados['df_renda'].map(lambda x: formatar_brl(x, para_tabela=True));
        else:
            df_renda_formatado = dados['df_renda'].map(lambda x: "---" if x > 0 else "")
        st.dataframe(df_renda_formatado, use_container_width=True)

    # 4. Exibir Gráficos
    st.subheader("Resumo Financeiro do Mês")
    if figuras['resumo']:
        st.pyplot(figuras['resumo'])
    else:
        st.error("Erro ao gerar gráfico de resumo.")

    col_graf1, col_graf2 = st.columns(2)
    with col_graf1:
        st.subheader("Composição das Despesas")
        if figuras['despesas_donut']:
            st.pyplot(figuras['despesas_donut'])
            # Tabela do Donut
            labels_donut = figuras.get('labels_donut', [])
            if visivel:
                st.dataframe(pd.DataFrame({'Categoria': [l.split(' (')[0] for l in labels_donut],
                                           'Valor': [l.split(' (')[1].replace(')', '') for l in labels_donut]}),
                             use_container_width=True)
            else:
                 st.dataframe(pd.DataFrame({'Categoria': [l.split(' (')[0] for l in labels_donut],
                                           'Valor': "---"}),
                             use_container_width=True)
        else:
            st.info("Nenhuma despesa registrada neste mês para o gráfico de pizza.")
    
    with col_graf2:
        st.subheader("Orçamento vs. Gasto")
        if figuras['orcamento']:
            st.pyplot(figuras['orcamento'])
        else:
            st.info("Nenhum orçamento definido ou gasto registrado.")

    st.subheader("Evolução da Reserva (Investimento)")
    if figuras['reserva']:
        st.pyplot(figuras['reserva'])
    else:
        st.info("Nenhum dado na Reserva para exibir um gráfico.")


def gerar_dados_relatorio_anual(conn, user_id, ano_input):
    """Gera os DataFrames e totais para o relatório anual."""
    dados = {}
    
    with conn.cursor() as cursor:
        cursor.execute("SELECT nome, cor FROM categorias_despesa WHERE user_id = %s ORDER BY nome", (user_id,));
        categorias_db = cursor.fetchall()
        cursor.execute(
            "SELECT DISTINCT categoria_nome FROM log_buffer WHERE user_id = %s AND tipo = 'despesa' AND TO_CHAR(data, 'YYYY') = %s AND categoria_nome NOT IN (SELECT nome FROM categorias_despesa WHERE user_id = %s)",
            (user_id, str(ano_input), user_id));
        categorias_dinamicas = cursor.fetchall()
        
        lista_categorias_raw = [cat['nome'] for cat in categorias_db] + [cat['categoria_nome'] for cat in categorias_dinamicas]
        lista_categorias = sorted(list(set(lista_categorias_raw)))
        
        df_matriz = pd.DataFrame(index=lista_categorias, columns=MESES_BR, data=0.0)

        for mes_index, mes_nome in enumerate(MESES_BR):
            mes_num = mes_index + 1
            primeiro_dia_mes_str = f"{ano_input}-{mes_num:02d}-01"
            # TO_CHAR(data, 'YYYY-MM') é mais eficiente para PostgreSQL
            query = "SELECT categoria_nome, SUM(valor) as total_mes FROM log_buffer WHERE user_id = %s AND tipo = 'despesa' AND TO_CHAR(data, 'YYYY-MM') = %s GROUP BY categoria_nome"
            cursor.execute(query, (user_id, f"{ano_input}-{mes_num:02d}"));
            gastos_do_mes = cursor.fetchall()
            for gasto in gastos_do_mes:
                if gasto['categoria_nome'] in df_matriz.index: 
                    df_matriz.at[gasto['categoria_nome'], mes_nome] += float(gasto['total_mes'])

        df_matriz_agrupada = df_matriz.groupby(level=0).sum()
        df_matriz_agrupada['Total Anual'] = df_matriz_agrupada.sum(axis=1);
        df_matriz_agrupada.loc['Total Mensal'] = df_matriz_agrupada.sum(axis=0)
        dados['df_matriz_agrupada'] = df_matriz_agrupada
        
        dados_anuais = []
        for mes_index, mes_nome in enumerate(MESES_BR):
            mes_num = mes_index + 1;
            primeiro_dia_mes = datetime(ano_input, mes_num, 1);
            data_limite_fim_mes = (primeiro_dia_mes.replace(day=28) + timedelta(days=4)).replace(day=1)
            total_despesas_mes = df_matriz_agrupada.at['Total Mensal', mes_nome]
            
            saldo_buffer_fim_mes = calcular_saldo_buffer(conn, user_id, data_limite=data_limite_fim_mes)
            dados_anuais.append(
                {'Mês': mes_nome, 'Total Despesas': total_despesas_mes, 'Saldo Final Buffer': saldo_buffer_fim_mes})
        
        dados['df_anual'] = pd.DataFrame(dados_anuais)
    
    return dados

def gerar_figuras_relatorio_anual(dados, ano_input, visivel=True):
    """Gera os gráficos (figuras Matplotlib) para o relatório anual."""
    figuras = {}
    df_anual = dados['df_anual']
    
    try:
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 10), sharex=True)
        
        # Gráfico 1: Despesas
        ax1.bar(df_anual['Mês'], df_anual['Total Despesas'], color='#FF7F50');
        ax1.set_title('Despesas Mensais', fontsize=16, pad=10);
        ax1.grid(axis='y', linestyle='--', alpha=0.7);
        ax1.set_frame_on(False)
        
        # Gráfico 2: Saldo
        ax2.bar(df_anual['Mês'], df_anual['Saldo Final Buffer'], color='#1E90FF');
        ax2.set_title('Saldo Final do Buffer (Cumulativo)', fontsize=16, pad=10);
        ax2.grid(axis='y', linestyle='--', alpha=0.7);
        ax2.set_frame_on(False);
        ax2.axhline(0, color='red', linestyle='--', linewidth=1)
        
        if visivel:
            ax1.set_ylabel('Total Despesas (R$)', fontsize=12);
            for i, valor in enumerate(df_anual['Total Despesas']):
                if valor > 0: ax1.text(i, valor, formatar_brl(valor), ha='center', va='bottom', fontsize=9)
            
            ax2.set_ylabel('Saldo Final (R$)', fontsize=12);
            for i, valor in enumerate(df_anual['Saldo Final Buffer']): 
                ax2.text(i, valor, formatar_brl(valor), ha='center', va='bottom', fontsize=9)
        else:
            ax1.set_ylabel('Total Despesas (Oculto)', fontsize=12);
            ax1.set_yticklabels([])
            ax2.set_ylabel('Saldo Final (Oculto)', fontsize=12);
            ax2.set_yticklabels([])
            
        plt.xlabel('Mês', fontsize=12);
        plt.tight_layout(pad=3.0);
        figuras['fluxo_caixa'] = fig
    except Exception:
        figuras['fluxo_caixa'] = None
        
    return figuras

# --- Página 5: Relatório Anual (Refatorada) ---
def pagina_relatorio_anual(conn, user_id):
    st.title("🗓️ Relatório Anual");
    ano_atual = datetime.now().year;
    
    # Seletor movido para o sidebar
    ano_input = st.sidebar.number_input("Ano para Análise (Anual)", min_value=2020, max_value=ano_atual + 5, value=ano_atual, key="anual_ano");
    st.header(f"Exibindo relatório anual para: {ano_input}")
    
    visivel = st.session_state.get('saldo_visivel', True)

    try:
        # 1. Gerar Dados
        dados = gerar_dados_relatorio_anual(conn, user_id, ano_input)
        
        # 2. Gerar Figuras
        figuras = gerar_figuras_relatorio_anual(dados, ano_input, visivel)
        
        # 3. Exibir Tabela Matriz
        st.subheader(f"Matriz de Gastos Anual - {ano_input}")
        df_matriz_agrupada = dados['df_matriz_agrupada']
        if visivel:
            df_matriz_formatada = df_matriz_agrupada.map(lambda x: formatar_brl(x, para_tabela=True));
        else:
            df_matriz_formatada = df_matriz_agrupada.map(lambda x: "---" if x > 0 else "")
        st.dataframe(df_matriz_formatada, use_container_width=True)

        st.markdown("---")

        # 4. Exibir Gráfico de Fluxo de Caixa
        st.subheader(f"Fluxo de Caixa Anual do Buffer - {ano_input}")
        if figuras['fluxo_caixa']:
            st.pyplot(figuras['fluxo_caixa'])
        else:
            st.error("Erro ao gerar gráfico anual.")

        # 5. Exibir Tabela Anual
        st.subheader(f"Dados Anuais (Buffer) - {ano_input}");
        df_anual = dados['df_anual']
        df_anual_formatado = df_anual.copy()
        if visivel:
            df_anual_formatado['Total Despesas'] = df_anual_formatado['Total Despesas'].apply(lambda x: formatar_brl(x))
            df_anual_formatado['Saldo Final Buffer'] = df_anual_formatado['Saldo Final Buffer'].apply(lambda x: formatar_brl(x))
        else:
            df_anual_formatado['Total Despesas'] = "---"
            df_anual_formatado['Saldo Final Buffer'] = "---"
        st.dataframe(df_anual_formatado, use_container_width=True)
    
    except Exception as e_graf:
        st.error(f"Erro ao gerar relatórios anuais: {e_graf}")
        st.exception(e_graf)

# --- FIM DA REFATORAÇÃO ---

# --- NOVO (Feature 5): Função de Exportação (sem email) ---
def exportar_relatorio_para_zip(conn, user_id, ano, mes_num=None):
    """
    Gera todos os relatórios (figuras e tabelas) para um período,
    salva em arquivos .png/.txt e compacta em um .zip.
    """
    if os.path.exists(PASTA_TEMP_EXPORT):
        shutil.rmtree(PASTA_TEMP_EXPORT)
    os.makedirs(PASTA_TEMP_EXPORT, exist_ok=True)

    try:
        if mes_num:
            # --- Lógica de Exportação Mensal ---
            mes_nome = MESES_BR[mes_num - 1]
            st.write(f"Gerando dados para {mes_nome}/{ano}...")
            primeiro_dia_mes = datetime(ano, mes_num, 1)
            ultimo_dia_mes = (primeiro_dia_mes.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(seconds=1)
            
            dados = gerar_dados_relatorio_mensal(conn, user_id, ano, mes_num, primeiro_dia_mes, ultimo_dia_mes)
            figuras = gerar_figuras_relatorio_mensal(dados, f"{mes_nome}_{ano}", visivel=True) # Força visível
            
            nome_zip = f"Relatorio_Mensal_{st.session_state.username}_{ano}_{mes_num:02d}_{mes_nome}.zip"
            
            # Salvar Tabelas
            dados['df_despesa'].to_csv(os.path.join(PASTA_TEMP_EXPORT, "Tabela_Despesas_Grade.txt"), sep="\t")
            dados['df_renda'].to_csv(os.path.join(PASTA_TEMP_EXPORT, "Tabela_Rendas_Grade.txt"), sep="\t")
            
            # Salvar Gráficos
            if figuras['resumo']: figuras['resumo'].savefig(os.path.join(PASTA_TEMP_EXPORT, "Grafico_Resumo_Financeiro.png"))
            if figuras['despesas_donut']: figuras['despesas_donut'].savefig(os.path.join(PASTA_TEMP_EXPORT, "Grafico_Despesas_Pizza.png"))
            if figuras['orcamento']: figuras['orcamento'].savefig(os.path.join(PASTA_TEMP_EXPORT, "Grafico_Orcamento_vs_Gasto.png"))
            if figuras['reserva']: figuras['reserva'].savefig(os.path.join(PASTA_TEMP_EXPORT, "Grafico_Evolucao_Reserva.png"))

        else:
            # --- Lógica de Exportação Anual ---
            st.write(f"Gerando dados para o ano {ano}...")
            dados = gerar_dados_relatorio_anual(conn, user_id, ano)
            figuras = gerar_figuras_relatorio_anual(dados, ano, visivel=True) # Força visível
            
            nome_zip = f"Relatorio_Anual_{st.session_state.username}_{ano}.zip"
            
            # Salvar Tabelas
            dados['df_matriz_agrupada'].to_csv(os.path.join(PASTA_TEMP_EXPORT, "Tabela_Matriz_Gastos_Anual.txt"), sep="\t")
            dados['df_anual'].to_csv(os.path.join(PASTA_TEMP_EXPORT, "Tabela_Fluxo_Caixa_Anual.txt"), sep="\t")
            
            # Salvar Gráfico
            if figuras['fluxo_caixa']: figuras['fluxo_caixa'].savefig(os.path.join(PASTA_TEMP_EXPORT, "Grafico_Fluxo_Caixa_Anual.png"))

        # Compactar tudo
        caminho_zip = os.path.join(f"{nome_zip}")
        with zipfile.ZipFile(caminho_zip, 'w', zipfile.ZIP_DEFLATED) as zipf:
            for root, _, files in os.walk(PASTA_TEMP_EXPORT):
                for file in files:
                    zipf.write(os.path.join(root, file), arcname=file)
        
        st.success(f"Relatório '{nome_zip}' gerado com sucesso!")
        return caminho_zip

    except Exception as e:
        st.error(f"Erro ao exportar relatório: {e}")
        st.exception(e)
        return None
    finally:
        # Limpa a pasta temporária
        if os.path.exists(PASTA_TEMP_EXPORT):
            shutil.rmtree(PASTA_TEMP_EXPORT)


# --- Página 6: Configurações ---
def pagina_configuracoes(conn, user_id):
    st.title("⚙️ Configurações e Ferramentas");
    st.info("Use estas ferramentas para manter seu diário atualizado e seguro.")
    
    # --- MODIFICADO (Features 2 e 5): Abas atualizadas ---
    tab1, tab2, tab3, tab4, tab5, tab6 = st.tabs([
        "Gerenciar Categorias", 
        "Reconciliar Saldos", 
        "Backup / Restauração", 
        "Arquivar Mês Anterior", # Nova
        "Arquivar Ano Anterior",
        "⚠️ Excluir Conta" # Nova
    ])
    # --- FIM DA MODIFICAÇÃO ---

    with tab1:
        st.subheader("Gerenciar Categorias")
        with st.expander("Adicionar Novas Categorias"):
            col1, col2 = st.columns(2)
            with col1:
                with st.form("form_add_despesa"):
                    st.write("**Nova Categoria de Despesa**");
                    nome_categoria = st.text_input("Nome da nova DESPESA");
                    tipo = st.selectbox("Tipo de Despesa", ["variavel", "fixo"],
                                        help="Variável = pede itens. Fixo = pede valor total.");
                    vencimento = st.number_input("Dia de Vencimento (0 se não houver)", min_value=0, max_value=31,
                                                 step=1, format="%d");
                    orcamento = st.number_input("Orçamento (Meta) Mensal (R$)", min_value=0.0, format="%.2f")
                    cor = st.color_picker("Cor da Categoria", get_random_hex_color())
                    submit_despesa = st.form_submit_button("Adicionar Despesa")
                    if submit_despesa:
                        if not nome_categoria:
                            st.error("O nome da categoria não pode estar vazio.")
                        elif nome_categoria.lower().strip() == "cartão de crédito":
                            st.error("'Cartão de Crédito' é uma categoria especial do sistema.")
                        else:
                            try:
                                with conn.cursor() as cursor:
                                    cursor.execute(
                                        "INSERT INTO categorias_despesa (user_id, nome, tipo, orcamento, vencimento, cor) VALUES (%s, %s, %s, %s, %s, %s)",
                                        (user_id, nome_categoria, tipo, orcamento, vencimento, cor));
                                st.success(f"Categoria '{nome_categoria}' (Tipo: {tipo}) adicionada!");
                                st.rerun()
                            except (Exception, psycopg2.Error) as e:
                                if "unique constraint" in str(e).lower() or "duplicate key" in str(e).lower():
                                    st.error(f"Erro: A categoria '{nome_categoria}' já existe para este usuário.")
                                else:
                                    st.error(f"Erro ao salvar: {e}")
            with col2:
                with st.form("form_add_renda"):
                    st.write("**Nova Categoria de Renda**");
                    nome_entrada = st.text_input("Nome da nova RENDA");
                    submit_renda = st.form_submit_button("Adicionar Renda")
                    if submit_renda:
                        if not nome_entrada:
                            st.error("O nome da renda não pode estar vazio.")
                        else:
                            try:
                                with conn.cursor() as cursor:
                                    cursor.execute("INSERT INTO categorias_renda (user_id, nome) VALUES (%s, %s)",
                                                   (user_id, nome_entrada));
                                st.success(f"Categoria de renda '{nome_entrada}' adicionada!");
                                st.rerun()
                            except (Exception, psycopg2.Error) as e:
                                if "unique constraint" in str(e).lower() or "duplicate key" in str(e).lower():
                                    st.error(f"Erro: A categoria '{nome_entrada}' já existe para este usuário.")
                                else:
                                    st.error(f"Erro ao salvar: {e}")

        st.markdown("---");
        st.subheader("Editar Categorias de Despesa Existentes (V6.2)")
        
        categorias_db = get_categorias(conn, user_id, tipo='despesa')
        
        if not categorias_db:
            st.info("Nenhuma categoria de despesa para editar.")
        else:
            for cat in categorias_db:
                with st.form(key=f"form_edit_cat_{cat['id']}"):
                    st.write(f"**{cat['nome']}** (Tipo: {cat['tipo']})");
                    col1, col2, col3 = st.columns(3)
                    novo_orcamento = col1.number_input("Orçamento", value=float(cat['orcamento']), min_value=0.0,
                                                       format="%.2f", key=f"orc_{cat['id']}")
                    nova_cor = col2.color_picker("Cor", value=cat['cor'], key=f"cor_{cat['id']}")
                    novo_vencimento = col3.number_input("Venc.", value=cat['vencimento'], min_value=0, max_value=31,
                                                        step=1, format="%d", key=f"venc_{cat['id']}")
                    submit_edit = st.form_submit_button("Salvar Mudanças")
                    if submit_edit:
                        try:
                            with conn.cursor() as cursor:
                                cursor.execute(
                                    "UPDATE categorias_despesa SET orcamento = %s, cor = %s, vencimento = %s WHERE id = %s AND user_id = %s",
                                    (novo_orcamento, nova_cor, novo_vencimento, cat['id'], user_id));
                            st.success(f"Categoria '{cat['nome']}' atualizada!");
                            st.rerun()
                        except (Exception, psycopg2.Error) as e:
                            st.error(f"Erro ao atualizar '{cat['nome']}': {e}")
    with tab2:
        st.subheader("Reconciliar Saldos (Corrigir Esquecimentos)");
        st.write("Se o saldo do app não bate com o do seu banco, ajuste-o aqui.")
        
        # --- MODIFICADO (Feature 1): Oculta saldo ---
        visivel = st.session_state.get('saldo_visivel', True)
        
        st.markdown("---");
        st.write("**1. Reconciliação do Buffer (Conta Corrente)**");
        saldo_calculado_buffer = calcular_saldo_buffer(conn, user_id)
        
        if visivel:
            st.markdown(f"O Diário calcula que seu Saldo Buffer é: **{formatar_brl(saldo_calculado_buffer)}**")
        else:
            st.markdown(f"O Diário calcula que seu Saldo Buffer é: **---**")
        
        saldo_real_buffer = st.number_input("Qual é o seu saldo REAL do Buffer (na sua conta bancária)?",
                                            value=saldo_calculado_buffer, format="%.2f")
        if st.button("Reconciliar Buffer"):
            diferenca_buffer = saldo_real_buffer - saldo_calculado_buffer
            if abs(diferenca_buffer) < 0.01:
                st.success("Saldo do Buffer já está correto. Nenhuma ação necessária.")
            else:
                try:
                    data_hoje = datetime.now()
                    if diferenca_buffer > 0:
                        salvar_transacao_buffer(conn, user_id, data_hoje, 'renda', 'Ajuste de Saldo (Renda)',
                                                diferenca_buffer); 
                        st.success(f"Lançada uma RENDA de ajuste de {formatar_brl(diferenca_buffer)} no Buffer."); 
                        st.rerun()
                    else:
                        salvar_transacao_buffer(conn, user_id, data_hoje, 'despesa', 'Ajuste de Saldo (Despesa)',
                                                abs(diferenca_buffer)); 
                        st.success(f"Lançada uma DESPESA de ajuste de {formatar_brl(abs(diferenca_buffer))} no Buffer."); 
                        st.rerun()
                except (Exception, psycopg2.Error) as e:
                    st.error(f"Erro ao reconciliar Buffer: {e}")
        
        st.markdown("---");
        st.write("**2. Reconciliação da Reserva (Investimento)**");
        saldo_calculado_reserva = calcular_saldo_reserva(conn, user_id)
        
        if visivel:
            st.markdown(f"O Diário calcula que seu Saldo Reserva é: **{formatar_brl(saldo_calculado_reserva)}**")
        else:
            st.markdown(f"O Diário calcula que seu Saldo Reserva é: **---**")
            
        saldo_real_reserva = st.number_input("Qual é o seu saldo REAL da Reserva (no seu app do banco)?",
                                             value=saldo_calculado_reserva, format="%.2f")
        if st.button("Reconciliar Reserva"):
            diferenca_reserva = saldo_real_reserva - saldo_calculado_reserva
            if abs(diferenca_reserva) < 0.01:
                st.success("Saldo da Reserva já está correto.")
            else:
                try:
                    data_log = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    if diferenca_reserva > 0:
                        tipo = "Juros"; categoria = "Ajuste de Saldo (Juros)"; valor_bruto = diferenca_reserva; valor_liquido = diferenca_reserva; impostos = 0; 
                        st.success(f"Lançado um AJUSTE (Juros) de {formatar_brl(diferenca_reserva)} na Reserva.")
                    else:
                        tipo = "Resgate"; categoria = "Ajuste de Saldo (Resgate)"; valor_bruto = diferenca_reserva; valor_liquido = diferenca_reserva; impostos = 0; 
                        st.success(f"Lançado um AJUSTE (Resgate) de {formatar_brl(diferenca_reserva)} na Reserva.")
                    
                    with conn.cursor() as cursor:
                        cursor.execute(
                            "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (user_id, data_log, tipo, categoria, valor_bruto, valor_liquido, impostos));
                    st.rerun()
                except (Exception, psycopg2.Error) as e:
                    st.error(f"Erro ao reconciliar Reserva: {e}")
    with tab3:
        st.subheader("Backup e Restauração");
        st.write("Cria um backup .zip contendo o script do app.")
        st.info("Nota: O backup do banco de dados agora é gerenciado pelo seu provedor de nuvem (ex: Neon).")
        
        # --- MODIFICADO: A lógica de backup local (SQLite) não se aplica aqui ---
        # A lógica original já estava correta para o GitHub
        if st.button("Criar Backup do Script"):
            data_backup = datetime.now().strftime("%Y-%m-%d_%H%M%S");
            nome_zip = f"backup_script_{st.session_state.username}_{data_backup}.zip"
            try:
                # No Streamlit Cloud, não podemos escrever no disco facilmente,
                # então criamos o download button direto
                if os.path.exists(ARQUIVO_SCRIPT):
                    with open(ARQUIVO_SCRIPT, "rb") as fp_script:
                        script_data = fp_script.read()
                    
                    # Criamos um zip em memória (requer 'io')
                    import io
                    zip_buffer = io.BytesIO()
                    with zipfile.ZipFile(zip_buffer, 'w', zipfile.ZIP_DEFLATED) as zipf:
                        zipf.writestr(ARQUIVO_SCRIPT, script_data)
                    
                    st.success(f"Backup do script '{ARQUIVO_SCRIPT}' gerado.")
                    st.download_button(
                        label="Baixar Backup do Script",
                        data=zip_buffer.getvalue(),
                        file_name=nome_zip,
                        mime="application/zip"
                    )
                else:
                    st.warning(f"Não foi possível localizar o arquivo {ARQUIVO_SCRIPT} para backup.")
            except Exception as e:
                st.error(f"Erro ao criar backup: {e}")
        
        st.markdown("---");
        st.subheader("Restaurar Script");
        st.warning("A funcionalidade de restaurar (upload) não é suportada diretamente no Streamlit Cloud. Você deve atualizar o app via GitHub.")

    # --- NOVO (Feature 5): Aba de Arquivamento Mensal ---
    with tab4:
        st.subheader("Fechar e Arquivar um Mês Anterior");
        st.warning("PERIGO: Esta ação é irreversível. Faça um BACKUP (na aba ao lado) antes de continuar.")
        st.info("Lembre-se: Esta função NÃO recalcula o saldo inicial. Use-a apenas para limpar meses antigos do ano corrente.")

        data_hoje = datetime.now()
        ano_default = data_hoje.year
        mes_default = data_hoje.month - 1
        if mes_default == 0:
            mes_default = 12
            ano_default -= 1

        ano_para_fechar_mes = st.number_input("Qual o ANO do mês que deseja arquivar?", min_value=2020, max_value=data_hoje.year, value=ano_default, step=1, format="%d", key="archive_mes_ano")
        mes_para_fechar_num = st.selectbox("Qual o MÊS que deseja arquivar?", options=range(1, 13), format_func=lambda x: MESES_BR[x-1], index=mes_default-1, key="archive_mes_num")
        mes_para_fechar_nome = MESES_BR[mes_para_fechar_num - 1].upper()
        
        chave_confirmacao_mes = f"FECHAR {mes_para_fechar_nome} {ano_para_fechar_mes}"
        
        # --- Lógica de 2 Etapas ---
        zip_path_mes_key = f"zip_path_mes_{ano_para_fechar_mes}_{mes_para_fechar_num}"

        st.markdown("---")
        st.info("Este é um processo de duas etapas: 1. Gerar Relatório, 2. Concluir Arquivamento.")

        if st.button(f"1. Gerar Relatório para {mes_para_fechar_nome}/{ano_para_fechar_mes}", key="btn_gerar_zip_mes"):
            with st.spinner("Gerando relatório..."):
                caminho_zip = exportar_relatorio_para_zip(conn, user_id, ano_para_fechar_mes, mes_para_fechar_num)
                if caminho_zip:
                    st.session_state[zip_path_mes_key] = caminho_zip
                else:
                    st.error("Falha ao gerar o relatório .zip.")

        if zip_path_mes_key in st.session_state and st.session_state[zip_path_mes_key]:
            st.markdown("---")
            st.subheader("Etapa 2: Baixar e Concluir")
            st.success("Relatório gerado!")
            caminho_zip = st.session_state[zip_path_mes_key]
            
            try:
                with open(caminho_zip, "rb") as fp:
                    st.download_button(
                        label=f"Baixar Relatório ({os.path.basename(caminho_zip)})",
                        data=fp,
                        file_name=os.path.basename(caminho_zip),
                        mime="application/zip",
                        on_click=lambda: os.remove(caminho_zip) # Tenta limpar após download
                    )
            except FileNotFoundError:
                st.error("Arquivo de relatório não encontrado. Por favor, gere novamente.")
                del st.session_state[zip_path_mes_key]
                st.rerun()

            st.markdown("---")
            confirm_text_archive_mes = st.text_input(f"Para confirmar o arquivamento, digite: '{chave_confirmacao_mes}'")
            
            if st.button(f"2. Concluir Arquivamento de {mes_para_fechar_nome}/{ano_para_fechar_mes}", key="btn_arquivar_mes"):
                if confirm_text_archive_mes != chave_confirmacao_mes:
                    st.error("Confirmação falhou. Arquivamento cancelado.")
                else:
                    conn.autocommit = False
                    try:
                        with st.spinner(f"Arquivando {mes_para_fechar_nome}/{ano_para_fechar_mes}..."):
                            with conn.cursor() as cursor:
                                mes_ano_str = f"{ano_para_fechar_mes}-{mes_para_fechar_num:02d}"
                                
                                st.write("Copiando dados para o arquivo morto...")
                                cursor.execute(f"INSERT INTO log_buffer_arquivado SELECT * FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY-MM') = %s", (user_id, mes_ano_str))
                                cursor.execute(f"INSERT INTO log_itens_arquivado SELECT * FROM log_itens WHERE user_id = %s AND id_transacao_buffer IN (SELECT id FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY-MM') = %s)", (user_id, user_id, mes_ano_str))
                                cursor.execute(f"INSERT INTO log_reserva_arquivado SELECT * FROM log_reserva WHERE user_id = %s AND TO_CHAR(data, 'YYYY-MM') = %s", (user_id, mes_ano_str))
                                cursor.execute(f"INSERT INTO log_cartao_arquivado SELECT * FROM log_cartao WHERE user_id = %s AND TO_CHAR(data, 'YYYY-MM') = %s AND valor_total <= valor_pago", (user_id, mes_ano_str))

                                st.write("Limpando dados antigos das tabelas ativas...")
                                cursor.execute(f"DELETE FROM log_itens WHERE user_id = %s AND id_transacao_buffer IN (SELECT id FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY-MM') = %s)", (user_id, user_id, mes_ano_str))
                                cursor.execute(f"DELETE FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY-MM') = %s", (user_id, mes_ano_str))
                                cursor.execute(f"DELETE FROM log_reserva WHERE user_id = %s AND TO_CHAR(data, 'YYYY-MM') = %s", (user_id, mes_ano_str))
                                cursor.execute(f"DELETE FROM log_cartao WHERE user_id = %s AND TO_CHAR(data, 'YYYY-MM') = %s AND valor_total <= valor_pago", (user_id, mes_ano_str))
                        
                        conn.commit()
                        st.success(f"\nSucesso! Mês {mes_para_fechar_nome}/{ano_para_fechar_mes} foi arquivado.")
                        st.warning("O aplicativo será recarregado.")
                        if zip_path_mes_key in st.session_state: del st.session_state[zip_path_mes_key]
                        st.rerun()
                    
                    except (Exception, psycopg2.Error) as e:
                        conn.rollback()
                        st.error(f"--- ERRO FATAL AO ARQUIVAR MÊS ---: {e}")
                        st.error("A operação foi revertida. Seus dados estão seguros.")
                    finally:
                        conn.autocommit = True
                        if zip_path_mes_key in st.session_state:
                            if os.path.exists(st.session_state[zip_path_mes_key]):
                                os.remove(st.session_state[zip_path_mes_key])
                            del st.session_state[zip_path_mes_key]
                            
    # --- MODIFICADO (Feature 5): Aba de Arquivamento Anual (com exportação) ---
    with tab5:
        st.subheader("Fechar e Arquivar o Ano Anterior");
        st.warning("PERIGO: Esta ação é irreversível. Faça um BACKUP do seu banco de dados na nuvem (ex: no painel do Neon) antes de continuar.")

        ano_atual = datetime.now().year
        ano_para_fechar = st.number_input(f"Qual ano você deseja fechar e arquivar? (Ex: {ano_atual - 1})",
                                          min_value=2020, max_value=ano_atual - 1, value=ano_atual - 1, step=1,
                                          format="%d", key="archive_ano_ano")
        
        chave_confirmacao_ano = f"FECHAR {ano_para_fechar}"
        zip_path_ano_key = f"zip_path_ano_{ano_para_fechar}"

        st.markdown("---")
        st.info("Este é um processo de duas etapas: 1. Gerar Relatório, 2. Concluir Arquivamento.")
        
        if st.button(f"1. Gerar Relatório Anual para {ano_para_fechar}", key="btn_gerar_zip_ano"):
            with st.spinner("Gerando relatório anual..."):
                caminho_zip = exportar_relatorio_para_zip(conn, user_id, ano_para_fechar)
                if caminho_zip:
                    st.session_state[zip_path_ano_key] = caminho_zip
                else:
                    st.error("Falha ao gerar o relatório .zip.")
        
        if zip_path_ano_key in st.session_state and st.session_state[zip_path_ano_key]:
            st.markdown("---")
            st.subheader("Etapa 2: Baixar e Concluir")
            st.success("Relatório anual gerado!")
            caminho_zip_ano = st.session_state[zip_path_ano_key]
            
            try:
                with open(caminho_zip_ano, "rb") as fp_ano:
                    st.download_button(
                        label=f"Baixar Relatório ({os.path.basename(caminho_zip_ano)})",
                        data=fp_ano,
                        file_name=os.path.basename(caminho_zip_ano),
                        mime="application/zip",
                        on_click=lambda: os.remove(caminho_zip_ano) # Tenta limpar após download
                    )
            except FileNotFoundError:
                st.error("Arquivo de relatório não encontrado. Por favor, gere novamente.")
                del st.session_state[zip_path_ano_key]
                st.rerun()

            st.markdown("---")
            confirm_text_archive_ano = st.text_input(f"Para confirmar o arquivamento, digite: '{chave_confirmacao_ano}'")

            if st.button(f"2. Concluir Arquivamento de {ano_para_fechar}", key="btn_arquivar_ano"):
                if confirm_text_archive_ano != chave_confirmacao_ano:
                    st.error("Confirmação falhou. Arquivamento cancelado.")
                else:
                    conn.autocommit = False
                    try:
                        with st.spinner(f"Arquivando ano {ano_para_fechar}... Isso pode levar um momento..."):
                            with conn.cursor() as cursor:
                                data_limite_fim_ano = datetime(ano_para_fechar + 1, 1, 1)
                                saldo_final_buffer = calcular_saldo_buffer(conn, user_id, data_limite=data_limite_fim_ano)
                                saldo_final_reserva = calcular_saldo_reserva(conn, user_id, data_limite=data_limite_fim_ano)
                                st.write(
                                    f"Saldo Final do Buffer em 31/12/{ano_para_fechar}: {formatar_brl(saldo_final_buffer)}")
                                st.write(
                                    f"Saldo Final da Reserva em 31/12/{ano_para_fechar}: {formatar_brl(saldo_final_reserva)}")

                                ano_str = str(ano_para_fechar)

                                st.write("Copiando dados para o arquivo morto...")
                                # (Sintaxe PostgreSQL 'TO_CHAR' já estava correta)
                                cursor.execute(f"INSERT INTO log_buffer_arquivado SELECT * FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s", (user_id, ano_str))
                                cursor.execute(f"INSERT INTO log_itens_arquivado SELECT * FROM log_itens WHERE user_id = %s AND id_transacao_buffer IN (SELECT id FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s)", (user_id, user_id, ano_str))
                                cursor.execute(f"INSERT INTO log_reserva_arquivado SELECT * FROM log_reserva WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s", (user_id, ano_str))
                                cursor.execute(f"INSERT INTO log_cartao_arquivado SELECT * FROM log_cartao WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s AND valor_total <= valor_pago", (user_id, ano_str))

                                st.write("Limpando dados antigos das tabelas ativas...")
                                cursor.execute(f"DELETE FROM log_itens WHERE user_id = %s AND id_transacao_buffer IN (SELECT id FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s)", (user_id, user_id, ano_str))
                                cursor.execute(f"DELETE FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s", (user_id, ano_str))
                                cursor.execute(f"DELETE FROM log_reserva WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s", (user_id, ano_str))
                                cursor.execute(f"DELETE FROM log_cartao WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s AND valor_total <= valor_pago", (user_id, ano_str))

                                st.write("Atualizando saldos iniciais...")
                                salvar_configuracao_no_db(conn, user_id, "buffer_inicial", valor_numerico=saldo_final_buffer)
                                salvar_configuracao_no_db(conn, user_id, "reserva_inicial", valor_numerico=saldo_final_reserva)

                                data_log_novo = (data_limite_fim_ano + timedelta(seconds=1)).strftime('%Y-%m-%d %H:%M:%S')
                                cursor.execute(
                                    "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                    (user_id, data_log_novo, 'Aporte', 'Saldo Inicial (Pós-Arquivamento)',
                                     saldo_final_reserva, saldo_final_reserva, 0))

                        conn.commit()
                        st.success(f"\nSucesso! Ano {ano_para_fechar} foi fechado e arquivado.")
                        st.warning("O aplicativo será recarregado para refletir os novos saldos.")
                        if zip_path_ano_key in st.session_state: del st.session_state[zip_path_ano_key]
                        st.rerun()

                    except (Exception, psycopg2.Error) as e:
                        conn.rollback()
                        st.error(f"--- ERRO FATAL AO ARQUIVAR ---: {e}")
                        st.error("A operação foi revertida. Seus dados estão seguros.")
                    finally:
                        conn.autocommit = True
                        if zip_path_ano_key in st.session_state:
                            if os.path.exists(st.session_state[zip_path_ano_key]):
                                os.remove(st.session_state[zip_path_ano_key])
                            del st.session_state[zip_path_ano_key]

    # --- NOVO (Feature 2): Aba para Excluir Conta ---
    with tab6:
        st.subheader("⚠️ Excluir Conta Permanentemente")
        st.error(
            "ATENÇÃO: Esta ação é imediata e irreversível. Todos os seus dados (lançamentos, categorias, saldos, etc.) serão permanentemente apagados do banco de dados na nuvem.")
        st.warning("Não há como recuperar sua conta após a exclusão.")

        st.markdown("---")

        confirm_text_delete = st.text_input(
            f"Para confirmar, digite seu nome de usuário exatamente como ele aparece: '{st.session_state.username}'")

        if st.button("Eu entendo as consequências, excluir minha conta permanentemente"):
            if confirm_text_delete == st.session_state.username:
                try:
                    with st.spinner("Excluindo sua conta e todos os dados..."):
                        sucesso = excluir_conta_usuario(conn, user_id, confirm_text_delete)

                    if sucesso:
                        st.success("Exclusão concluída. Você será desconectado.")
                        # Limpa a sessão e força o logout/rerun
                        st.session_state.logged_in = False
                        st.session_state.user_id = None
                        st.session_state.username = None
                        st.session_state.primeiro_login = 0
                        st.session_state.saldo_visivel = True
                        if "pagina_atual" in st.session_state: del st.session_state.pagina_atual
                        st.rerun()
                    else:
                        # A função excluir_conta_usuario já mostrou o erro
                        pass

                except Exception as e:
                    st.error(f"Erro inesperado durante a exclusão: {e}")
            else:
                st.error("O nome de usuário digitado não confere. A exclusão foi cancelada.")
    # --- FIM DA ADIÇÃO ---


# --- ESTRUTURA PRINCIPAL DO APP ---
def main():
    """Função principal que orquestra o programa."""
    
    st.set_page_config(page_title="Diário Financeiro", layout="wide")

    # --- NOVO (Feature 3): CSS para Barra de Rolagem Mais Grossa ---
    st.markdown("""
    <style>
    /* Alvo para navegadores Webkit (Chrome, Safari, Edge, etc.) */
    ::-webkit-scrollbar {
        width: 12px; /* Largura da barra de rolagem */
    }
    
    ::-webkit-scrollbar-track {
        background: #2b2b2b; /* Cor da 'pista' da barra (fundo) */
        border-radius: 5px;
    }
    
    ::-webkit-scrollbar-thumb {
        background-color: #555; /* Cor do 'pegador' da barra */
        border-radius: 5px;
        border: 3px solid #2b2b2b; /* Borda da cor da pista para dar espaçamento */
    }
    
    ::-webkit-scrollbar-thumb:hover {
        background-color: #777; /* Cor do 'pegador' ao passar o mouse */
    }

    /* Alvo para Firefox */
    * {
        scrollbar-width: auto;
        scrollbar-color: #555 #2b2b2b;
    }
    </style>
    """, unsafe_allow_html=True)
    # --- FIM NOVO CSS ---


    if "database_url" not in st.secrets:
        st.error("Erro Crítico: A URL do banco de dados não foi configurada nos Segredos (Secrets) do Streamlit.")
        st.info("Por favor, adicione um Segredo chamado 'database_url' com a sua URL de conexão do PostgreSQL (Neon).")
        st.code("""
# Exemplo do que colocar nos Segredos do Streamlit:
[database_url]
url="postgres://user:password@host/dbname"
""")
        st.stop()
        
    conn = get_safe_db_connection()
    
    if not st.session_state.logged_in:
        st.title("Bem-vindo ao Diário Financeiro (V7.0 Cloud)")
        login_tab, register_tab = st.tabs(["Login", "Registrar Nova Conta"])
        with login_tab:
            with st.form("form_login"):
                username = st.text_input("Nome de Usuário");
                password = st.text_input("Senha", type="password");
                submit_login = st.form_submit_button("Entrar")
                if submit_login:
                    if not username or not password:
                        st.error("Por favor, preencha todos os campos.")
                    else:
                        user_data = autenticar_usuario(conn, username, password)
                        if user_data:
                            st.session_state.logged_in = True;
                            st.session_state.user_id = user_data['id'];
                            st.session_state.username = user_data['username'];
                            st.session_state.primeiro_login = user_data['primeiro_login']
                            st.success(f"Bem-vindo de volta, {username}!");
                            st.rerun()
                        else:
                            st.error("Usuário ou senha incorretos.")
        with register_tab:
            with st.form("form_register"):
                new_username = st.text_input("Escolha um Nome de Usuário");
                new_password = st.text_input("Escolha uma Senha", type="password");
                new_password_confirm = st.text_input("Confirme a Senha", type="password");
                submit_register = st.form_submit_button("Registrar")
                if submit_register:
                    if not new_username or not new_password:
                        st.error("Por favor, preencha todos os campos.")
                    elif new_password != new_password_confirm:
                        st.error("As senhas não coincidem.")
                    else:
                        sucesso = registrar_usuario(conn, new_username, new_password)
                        if sucesso: st.success(f"Usuário '{new_username}' registrado com sucesso!"); st.info(
                            "Agora você pode fazer o login na aba 'Login'.")

    else:
        if st.session_state.primeiro_login == 1:
            pagina_setup_inicial(conn, st.session_state.user_id)
        else:
            st.sidebar.title(f"Diário Financeiro (V7.0)")
            st.sidebar.write(f"Usuário: **{st.session_state.username}**")
            
            # --- MODIFICADO (Feature 2): Logout limpa a 'pagina_atual' ---
            if st.sidebar.button("Sair (Logout)"):
                st.session_state.logged_in = False;
                st.session_state.user_id = None;
                st.session_state.username = None;
                st.session_state.primeiro_login = 0
                st.session_state.saldo_visivel = True # Reseta
                if "pagina_atual" in st.session_state: del st.session_state.pagina_atual
                st.rerun()
            
            # --- NOVO (Feature 1): Botão de Ocultar Saldo ---
            if st.session_state.get('saldo_visivel', True):
                if st.sidebar.button("👁️ Ocultar Saldos", key="ocultar_saldos", use_container_width=True):
                    st.session_state.saldo_visivel = False
                    st.rerun()
            else:
                if st.sidebar.button("🔒 Mostrar Saldos", key="mostrar_saldos", use_container_width=True):
                    st.session_state.saldo_visivel = True
                    st.rerun()
            # --- FIM DA ADIÇÃO ---

            st.sidebar.write("---")

            saldo_buffer = calcular_saldo_buffer(conn, st.session_state.user_id)
            saldo_reserva = calcular_saldo_reserva(conn, st.session_state.user_id)
            lim_total, fat_aberta, lim_disp = calcular_saldos_cartao(conn, st.session_state.user_id)

            # --- MODIFICADO (Feature 1): Usa função com toggle ---
            st.sidebar.write("**Saldo Buffer**")
            st.sidebar.markdown(formatar_brl_sidebar_html_com_toggle(saldo_buffer), unsafe_allow_html=True)
            st.sidebar.write("**Saldo Reserva**")
            st.sidebar.markdown(formatar_brl_sidebar_html_com_toggle(saldo_reserva), unsafe_allow_html=True)
            st.sidebar.write("**Patrimônio Total**")
            patrimonio_total = saldo_buffer + saldo_reserva
            st.sidebar.markdown(formatar_brl_sidebar_html_com_toggle(patrimonio_total), unsafe_allow_html=True)
            st.sidebar.write("---")
            st.sidebar.write("**Limite Disponível Cartão**")
            st.sidebar.markdown(formatar_brl_sidebar_html_com_toggle(lim_disp), unsafe_allow_html=True)
            st.sidebar.write("**Dívida Cartão (Fatura Aberta)**")
            st.sidebar.markdown(formatar_brl_sidebar_html_com_toggle(-fat_aberta), unsafe_allow_html=True)
            st.sidebar.write("---")
            # --- FIM DA MODIFICAÇÃO ---

            paginas = {
                "Lançamentos Diários": {"funcao": pagina_lancamentos, "emoji": "💸"},
                "Gerenciar Cartão de Crédito": {"funcao": pagina_cartao_credito, "emoji": "💳"},
                "Gerenciar Reserva": {"funcao": pagina_reserva, "emoji": "📈"},
                "Relatório Mensal": {"funcao": pagina_relatorio_mensal, "emoji": "📊"},
                "Relatório Anual": {"funcao": pagina_relatorio_anual, "emoji": "🗓️"},
                "Configurações": {"funcao": pagina_configuracoes, "emoji": "⚙️"}
            }
            
            # --- MODIFICADO (Bugfix): Adiciona 'key' para manter a página ---
            pagina_selecionada = st.sidebar.radio("Navegação Principal", paginas.keys(),
                                                  format_func=lambda x: f"{paginas[x]['emoji']} {x}",
                                                  key="pagina_atual") # <-- Chave adicionada

            funcao_da_pagina = paginas[pagina_selecionada]["funcao"]
            if funcao_da_pagina:
                funcao_da_pagina(conn, st.session_state.user_id)


# --- Ponto de Entrada do Script ---
if __name__ == "__main__":
    main()
