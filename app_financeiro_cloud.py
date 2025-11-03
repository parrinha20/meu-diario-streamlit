import streamlit as st
import sqlite3  # Mantemos para 'sqlite3.Error'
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
import psycopg2  # Novo driver para PostgreSQL
import psycopg2.extras  # Para 'DictCursor'

# --- Nomes dos arquivos de dados ---
# ARQUIVO_DB não é mais necessário, pois usamos a URL
ARQUIVO_SCRIPT = os.path.basename(__file__)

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
    # Convertendo de 'Decimal' (PostgreSQL) para float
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
        cor = "#FFFFFF"  # Branco (Neutro)
    elif valor > 0:
        cor = "#09AB3A"  # Verde
    else:
        cor = "#FF4B4B"  # Vermelho
    formatado = f"R$ {abs(valor):,.2f}".replace(',', 'X').replace('.', ',').replace('X', '.')
    if valor < 0:
        formatado = f"-{formatado}"
    return f"<h{h_level} style='color: {cor}; margin-top: -10px; margin-bottom: -10px;'>{formatado}</h{h_level}>"


def get_random_hex_color():
    return f'#{random.randint(0, 0xFFFFFF):06x}'


# --- Funções de Banco de Dados (Conexão e Leitura) ---

@st.cache_resource
def get_db_connection():
    """Cria e armazena em cache a conexão com o banco de dados PostgreSQL."""
    try:
        # st.secrets["database_url"] lê o segredo configurado no Streamlit Cloud
        conn = psycopg2.connect(st.secrets["database_url"], cursor_factory=psycopg2.extras.DictCursor)
        return conn
    except Exception as e:
        st.error(f"Erro ao conectar ao banco de dados: {e}")
        st.info("Verifique se você configurou o 'database_url' nos Segredos (Secrets) do seu app no Streamlit Cloud.")
        st.stop()


def get_categorias(conn, user_id, tipo='despesa'):
    cursor = conn.cursor()
    if tipo == 'despesa':
        # SQL trocou ? por %s
        cursor.execute(
            "SELECT id, nome, tipo, orcamento, vencimento, cor FROM categorias_despesa WHERE user_id = %s AND tipo != 'cartao' ORDER BY nome",
            (user_id,))
    else:
        # SQL trocou ? por %s
        cursor.execute("SELECT id, nome FROM categorias_renda WHERE user_id = %s ORDER BY nome", (user_id,))

    # Adicionamos o .close() do cursor, boa prática no psycopg2
    categorias = cursor.fetchall()
    cursor.close()
    return categorias


def get_config_valor(conn, user_id, chave):
    cursor = conn.cursor()
    # SQL trocou ? por %s
    cursor.execute("SELECT valor_numerico, valor_texto FROM configuracao WHERE user_id = %s AND chave = %s",
                   (user_id, chave))
    val = cursor.fetchone()
    cursor.close()
    if val:
        return val['valor_numerico'] if val['valor_numerico'] is not None else val['valor_texto']
    return None


def calcular_saldos_cartao(conn, user_id):
    cursor = conn.cursor()
    limite_total = get_config_valor(conn, user_id, "cartao_limite_total") or 0
    # SQL trocou ? por %s
    cursor.execute(
        "SELECT SUM(valor_total - valor_pago) as fatura FROM log_cartao WHERE user_id = %s AND valor_total > valor_pago",
        (user_id,))
    resultado = cursor.fetchone()
    cursor.close()
    fatura_aberta = resultado['fatura'] if resultado and resultado['fatura'] is not None else 0
    limite_disponivel = float(limite_total) - float(fatura_aberta)
    return float(limite_total), float(fatura_aberta), float(limite_disponivel)


def get_primeiro_dia_mes(ano, mes_num):
    try:
        return datetime(ano, mes_num, 1)
    except Exception:
        return None


def calcular_saldo_buffer(conn, user_id, data_limite=None):
    cursor = conn.cursor()
    # SQL trocou ? por %s
    cursor.execute("SELECT valor_numerico FROM configuracao WHERE user_id = %s AND chave = 'buffer_inicial'",
                   (user_id,))
    saldo_inicial_row = cursor.fetchone()
    saldo = float(saldo_inicial_row['valor_numerico']) if saldo_inicial_row else 0.0

    query_rendas = "SELECT SUM(valor) as total FROM log_buffer WHERE user_id = %s AND tipo = 'renda'"
    params_rendas = [user_id]
    if data_limite:
        query_rendas += " AND data < %s"  # SQL trocou ? por %s
        params_rendas.append(data_limite.strftime('%Y-%m-%d'))
    cursor.execute(query_rendas, tuple(params_rendas))
    total_rendas = float(cursor.fetchone()['total'] or 0.0)

    query_despesas = "SELECT SUM(valor) as total FROM log_buffer WHERE user_id = %s AND tipo = 'despesa'"
    params_despesas = [user_id]
    if data_limite:
        query_despesas += " AND data < %s"  # SQL trocou ? por %s
        params_despesas.append(data_limite.strftime('%Y-%m-%d'))
    cursor.execute(query_despesas, tuple(params_despesas))
    total_despesas = float(cursor.fetchone()['total'] or 0.0)

    cursor.close()
    return saldo + total_rendas - total_despesas


def calcular_saldo_reserva(conn, user_id, data_limite=None):
    cursor = conn.cursor()
    query = "SELECT SUM(valor_liquido) as total FROM log_reserva WHERE user_id = %s"  # SQL trocou ? por %s
    params = [user_id]
    if data_limite:
        query_data_str = data_limite.strftime('%Y-%m-%d %H:%M:%S')
        query += f" AND data < %s"  # SQL trocou ? por %s
        params.append(query_data_str)
    cursor.execute(query, tuple(params))
    total_reserva = float(cursor.fetchone()['total'] or 0.0)
    cursor.close()
    return total_reserva


def calcular_juros_mes(conn, user_id, primeiro_dia_mes, ultimo_dia_mes):
    cursor = conn.cursor()
    juros = 0
    query = "SELECT SUM(valor_liquido) as total FROM log_reserva WHERE user_id = %s AND tipo = 'Juros' AND data >= %s AND data <= %s"  # SQL trocou ? por %s
    cursor.execute(query, (user_id, primeiro_dia_mes.strftime('%Y-%m-%d %H:%M:%S'),
                           ultimo_dia_mes.strftime('%Y-%m-%d %H:%M:%S')))
    juros = float(cursor.fetchone()['total'] or 0.0)
    cursor.close()
    return juros


def get_valor_gasto_sql(conn, user_id, data_inicio, data_fim):
    """Calcula o total de despesas (buffer) em um período."""
    cursor = conn.cursor()
    query = "SELECT SUM(valor) as total FROM log_buffer WHERE user_id = %s AND tipo = 'despesa' AND data >= %s AND data < %s"  # SQL trocou ? por %s
    cursor.execute(query, (user_id, data_inicio.strftime('%Y-%m-%d'), data_fim.strftime('%Y-%m-%d')))
    total = float(cursor.fetchone()['total'] or 0.0)
    cursor.close()
    return total


# --- Funções de Banco de Dados (Escrita - com user_id) ---
def salvar_configuracao_no_db(conn, user_id, chave, valor_numerico=None, valor_texto=None):
    # SQL trocou ? por %s
    # Adiciona 'ON CONFLICT' para fazer 'INSERT OR REPLACE' no PostgreSQL
    sql = ''' INSERT INTO configuracao(user_id, chave, valor_numerico, valor_texto) VALUES(%s,%s,%s,%s)
              ON CONFLICT (user_id, chave) DO UPDATE SET
              valor_numerico = EXCLUDED.valor_numerico,
              valor_texto = EXCLUDED.valor_texto
          '''
    cursor = conn.cursor();
    cursor.execute(sql, (user_id, chave, valor_numerico, valor_texto));
    conn.commit()
    cursor.close()


def salvar_transacao_buffer(conn, user_id, data, tipo, categoria_nome, valor):
    cursor = conn.cursor()
    # SQL trocou ? por %s
    cursor.execute("INSERT INTO log_buffer (user_id, data, tipo, categoria_nome, valor) VALUES (%s, %s, %s, %s, %s)",
                   (user_id, data.strftime('%Y-%m-%d'), tipo, categoria_nome, valor))
    conn.commit();
    # PostgreSQL não suporta lastrowid da mesma forma
    # Não vamos retornar, pois não é usado
    cursor.close()
    # return cursor.lastrowid -> Removido


def salvar_transacao_com_itens(conn, user_id, data, categoria_nome, valor_total, itens_lista):
    cursor = conn.cursor()
    try:
        # SQL trocou ? por %s
        # Adiciona 'RETURNING id' para pegar o ID da nova linha
        cursor.execute(
            "INSERT INTO log_buffer (user_id, data, tipo, categoria_nome, valor) VALUES (%s, %s, %s, %s, %s) RETURNING id",
            (user_id, data.strftime('%Y-%m-%d'), 'despesa', categoria_nome, valor_total))

        id_transacao = cursor.fetchone()['id']  # Pega o ID retornado

        for item in itens_lista:
            # SQL trocou ? por %s
            cursor.execute(
                "INSERT INTO log_itens (id_transacao_buffer, user_id, nome_item, quantidade, preco_unitario) VALUES (%s, %s, %s, %s, %s)",
                (id_transacao, user_id, item['nome_item'], item['quantidade'], item['preco_unitario']))
        conn.commit();
        st.success(f"Despesa '{categoria_nome}' (com {len(itens_lista)} itens) salva com sucesso!");
        st.session_state.itens_compra = []
    except (Exception, psycopg2.Error) as e:
        conn.rollback();
        st.error(f"Erro ao salvar despesa com itens: {e}")
    finally:
        cursor.close()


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
    cursor = conn.cursor();
    try:
        # SQL trocou ? por %s
        cursor.execute("INSERT INTO usuarios (username, password_hash, primeiro_login) VALUES (%s, %s, %s)",
                       (username, password_hash, 1));
        conn.commit()
        cursor.close()
        return True
    except (Exception, psycopg2.Error) as e:
        conn.rollback()
        cursor.close()
        # Tratamento de erro específico do PostgreSQL para 'UNIQUE constraint'
        if "unique constraint" in str(e).lower() or "duplicate key" in str(e).lower():
            st.error(f"Erro: O nome de usuário '{username}' já existe. Tente outro.");
        else:
            st.error(f"Erro ao registrar: {e}");
        return False


def autenticar_usuario(conn, username, password):
    cursor = conn.cursor();
    # SQL trocou ? por %s
    cursor.execute("SELECT * FROM usuarios WHERE username = %s", (username,));
    user = cursor.fetchone()
    cursor.close()
    if user and verificar_senha(password, user['password_hash']):
        return dict(user)  # DictCursor já retorna um dict-like
    return None


# --- Inicialização do Estado da Sessão (Session State) ---
if 'logged_in' not in st.session_state:
    st.session_state.logged_in = False;
    st.session_state.user_id = None;
    st.session_state.username = None;
    st.session_state.primeiro_login = 0
if 'itens_compra' not in st.session_state:
    st.session_state.itens_compra = []


# --- Página de Setup de Primeira Vez (Wizard - V6.2) ---
def pagina_setup_inicial(conn, user_id):
    st.title(f"Bem-vindo, {st.session_state.username}!");
    st.header("Configuração Inicial (Primeiros Passos)");
    st.warning("Como este é seu primeiro login, precisamos configurar sua conta.")
    with st.form(key="form_setup_inicial"):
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
            cursor = conn.cursor()
            try:
                # Salva Saldos
                salvar_configuracao_no_db(conn, user_id, "buffer_inicial", valor_numerico=valor_buffer);
                salvar_configuracao_no_db(conn, user_id, "reserva_inicial", valor_numerico=valor_reserva)

                # Loga o saldo inicial da reserva
                if valor_reserva > 0:
                    data_log = datetime.now().strftime('%Y-%m-%d %H:%M:%S');
                    # SQL trocou ? por %s
                    cursor.execute(
                        "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (user_id, data_log, 'Aporte', 'Saldo Inicial', valor_reserva, valor_reserva, 0))

                # Salva Categorias de Despesa
                for nome in despesas_input.splitlines():
                    if nome.strip():
                        cor_aleatoria = get_random_hex_color()
                        # SQL trocou ? por %s
                        cursor.execute(
                            "INSERT INTO categorias_despesa (user_id, nome, tipo, orcamento, vencimento, cor) VALUES (%s, %s, %s, %s, %s, %s)",
                            (user_id, nome.strip(), 'variavel', 0, 0, cor_aleatoria))

                # Salva Categorias de Renda
                for nome in rendas_input.splitlines():
                    if nome.strip():
                        # SQL trocou ? por %s
                        cursor.execute("INSERT INTO categorias_renda (user_id, nome) VALUES (%s, %s)",
                                       (user_id, nome.strip()))

                # Salva Configs do Cartão
                salvar_configuracao_no_db(conn, user_id, "cartao_limite_total", valor_numerico=lim_total);
                salvar_configuracao_no_db(conn, user_id, "cartao_dia_fechamento", valor_numerico=dia_fech);
                salvar_configuracao_no_db(conn, user_id, "cartao_dia_vencimento", valor_numerico=dia_venc)

                # Cria a categoria especial do cartão
                # SQL trocou ? por %s
                cursor.execute(
                    "INSERT INTO categorias_despesa (user_id, nome, tipo, orcamento, vencimento, cor) VALUES (%s, %s, %s, %s, %s, %s)",
                    (user_id, nome_cartao, 'cartao', 0, dia_venc, '#808080'))

                # Loga a "dívida inicial" do cartão
                divida_inicial = lim_total - lim_disp
                if divida_inicial > 0.005:
                    # SQL trocou ? por %s
                    cursor.execute(
                        "INSERT INTO log_cartao (user_id, data, nome, valor_total, parcelas_total, valor_parcela, valor_pago) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (user_id, datetime.now().strftime('%Y-%m-%d'), "Dívida Inicial", divida_inicial, 1,
                         divida_inicial, 0))

                # Marca o usuário como "não mais novo"
                # SQL trocou ? por %s
                cursor.execute("UPDATE usuarios SET primeiro_login = 0 WHERE id = %s", (user_id,))

                conn.commit();
                st.success("Configuração salva! O aplicativo será recarregado.");
                st.session_state.primeiro_login = 0;
                st.rerun()
            except (Exception, psycopg2.Error) as e:
                conn.rollback();
                st.error(f"Erro ao salvar configuração: {e}")
            finally:
                cursor.close()


# --- Página 1: Lançamentos Diários ---
def pagina_lancamentos(conn, user_id):
    st.title("💸 Lançamentos Diários")
    st.write("Registre suas despesas (saídas do Buffer) e rendas (entradas no Buffer).")

    saldo_buffer_atual = calcular_saldo_buffer(conn, user_id)
    st.markdown(f"Saldo atual do Buffer: **{formatar_brl(saldo_buffer_atual)}**")

    col1, col2 = st.columns(2)
    with col1:
        st.subheader("Registrar Despesa");
        categorias_despesa_db = get_categorias(conn, user_id, tipo='despesa')
        if not categorias_despesa_db: st.error(
            "Nenhuma categoria de despesa encontrada. Vá em 'Configurações' para adicionar."); return

        mapa_categorias_despesa = {cat['nome']: cat['tipo'] for cat in categorias_despesa_db};
        lista_nomes_despesa = list(mapa_categorias_despesa.keys())
        categoria_despesa = st.selectbox("Categoria da Despesa", options=lista_nomes_despesa);
        data_despesa = st.date_input("Data da Despesa", datetime.now(), key="data_despesa");
        tipo_selecionado = mapa_categorias_despesa.get(categoria_despesa, 'fixo')

        if tipo_selecionado == 'fixo':
            st.session_state.itens_compra = []
            valor_fixo = st.number_input("Valor da Despesa", min_value=0.01, format="%.2f", key="despesa_fixa_valor")
            if st.button("Salvar Despesa Fixa"):
                if valor_fixo > saldo_buffer_atual:
                    deficit = valor_fixo - saldo_buffer_atual;
                    st.error(
                        f"Saldo insuficiente! Você precisa de mais {formatar_brl(deficit)}. Vá para 'Gerenciar Reserva' e faça um resgate.")
                else:
                    try:
                        salvar_transacao_buffer(conn, user_id, data_despesa, 'despesa', categoria_despesa, valor_fixo)
                        st.success(f"Despesa '{categoria_despesa}' ({formatar_brl(-valor_fixo)}) salva!");
                        st.rerun()
                    except (Exception, psycopg2.Error) as e:
                        st.error(f"Erro ao salvar: {e}")
        else:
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
    col1.metric("Limite Total", formatar_brl(limite_total))
    col2.metric("Limite Disponível", formatar_brl(limite_disponivel),
                delta=formatar_brl(limite_disponivel - float(limite_total)), delta_color=(
            "off" if limite_disponivel == float(limite_total) else "normal" if limite_disponivel > 0 else "inverse"))
    col3.metric("Fatura Aberta (Dívida)", formatar_brl(-fatura_aberta),
                delta_color="inverse" if fatura_aberta > 0 else "off")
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
            if valor_total > limite_disponivel: st.warning(
                f"Atenção: Esta compra vai estourar seu limite! (Disponível: {formatar_brl(limite_disponivel)})"); aviso_limite = st.checkbox(
                "Estou ciente e desejo continuar (overlimit)")
            submit_compra = st.form_submit_button("Salvar Nova Compra")
            if submit_compra:
                if not nome_compra or valor_total <= 0:
                    st.error("Por favor, preencha o nome e o valor da compra.")
                elif valor_total > limite_disponivel and not aviso_limite:
                    st.error("A compra excede seu limite. Marque a caixa 'Estou ciente' para continuar.")
                else:
                    valor_parcela = valor_total / num_parcelas
                    cursor = conn.cursor()
                    try:
                        # SQL trocou ? por %s
                        cursor.execute(
                            "INSERT INTO log_cartao (user_id, data, nome, valor_total, parcelas_total, valor_parcela, valor_pago) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (user_id, data_compra.strftime('%Y-%m-%d'), nome_compra, valor_total, num_parcelas,
                             valor_parcela, 0));
                        conn.commit();
                        st.success(
                            f"Compra '{nome_compra}' ({num_parcelas}x de {formatar_brl(valor_parcela)}) registrada!");
                        st.rerun()
                    except (Exception, psycopg2.Error) as e:
                        conn.rollback()
                        st.error(f"Erro ao salvar a compra: {e}")
                    finally:
                        cursor.close()
    with tab2:
        st.subheader("Pagar a Fatura (Saída do Buffer)");
        st.write(
            "Esta ação registra uma *despesa* no seu Buffer e *amortiza* sua dívida no cartão, restaurando seu limite.")
        with st.form(key="form_pagar_fatura"):
            valor_pago = st.number_input("Valor TOTAL pago da fatura", min_value=0.01, format="%.2f");
            data_pagamento = st.date_input("Data do Pagamento", datetime.now());
            submit_pagamento = st.form_submit_button("Registrar Pagamento")
            if submit_pagamento:
                cursor = conn.cursor()
                try:
                    # SQL trocou ? por %s
                    cursor.execute("SELECT nome FROM categorias_despesa WHERE user_id = %s AND tipo = 'cartao' LIMIT 1",
                                   (user_id,));
                    cat_cartao = cursor.fetchone();
                    nome_cat_cartao = cat_cartao['nome'] if cat_cartao else "Pagamento Fatura Cartão"

                    salvar_transacao_buffer(conn, user_id, data_pagamento, 'despesa', nome_cat_cartao, valor_pago)

                    valor_a_amortizar = valor_pago;
                    compras_para_atualizar = [];
                    # SQL trocou ? por %s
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
                        # SQL trocou ? por %s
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
                    cursor.close()
    with tab3:
        st.subheader("Atualizar Limite Total");
        st.write(f"Seu limite total atual no registro é: **{formatar_brl(limite_total)}**")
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
    cursor = conn.cursor()
    # SQL trocou ? por %s
    cursor.execute("SELECT * FROM log_cartao WHERE user_id = %s AND valor_total > valor_pago", (user_id,))
    for compra in cursor.fetchall():
        valor_restante = float(compra["valor_total"]) - float(compra["valor_pago"])
        if valor_restante > 0.01:
            compras_ativas.append(
                {"Data": compra["data"], "Compra": compra["nome"], "Valor Total": float(compra["valor_total"]),
                 "Valor Pago": float(compra["valor_pago"]), "Valor Restante": valor_restante,
                 "Parcelas": f"{compra['parcelas_total']}x de {float(compra['valor_parcela']):.2f}"})
    cursor.close()
    if compras_ativas:
        df_cartao = pd.DataFrame(compras_ativas);
        st.dataframe(df_cartao, use_container_width=True)
    else:
        st.info("Nenhuma compra em aberto registrada. Você está em dia!")


# --- Página 3: Gerenciar Reserva ---
def pagina_reserva(conn, user_id):
    st.title("📈 Gerenciar Reserva (Investimento)");

    saldo_reserva_atual = calcular_saldo_reserva(conn, user_id);

    st.subheader("Resumo da Reserva")
    st.markdown(f"Saldo Atual da Reserva (Estimado): **{formatar_brl(saldo_reserva_atual)}**");
    st.markdown("---")

    tab1, tab2, tab3 = st.tabs(["Aporte (Buffer -> Reserva)", "Resgate (Reserva -> Buffer)", "Lançar Juros"])
    with tab1:
        st.subheader("Aporte (Buffer -> Reserva)");
        saldo_buffer_atual = calcular_saldo_buffer(conn, user_id);
        st.info(f"Seu saldo atual no Buffer é: {formatar_brl(saldo_buffer_atual)}")
        with st.form(key="form_aporte"):
            valor_aporte = st.number_input("Quanto você quer transferir do Buffer para a Reserva?", min_value=0.01,
                                           format="%.2f");
            data_aporte = st.date_input("Data do Aporte", datetime.now());
            submit_aporte = st.form_submit_button("Fazer Aporte")
            if submit_aporte:
                if valor_aporte > saldo_buffer_atual:
                    st.error(f"Saldo insuficiente! Você só tem {formatar_brl(saldo_buffer_atual)} no Buffer.")
                else:
                    cursor = conn.cursor()
                    try:
                        salvar_transacao_buffer(conn, user_id, data_aporte, 'despesa', 'Aporte para Reserva',
                                                valor_aporte);
                        data_log = data_aporte.strftime('%Y-%m-%d %H:%M:%S');
                        # SQL trocou ? por %s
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
                        cursor.close()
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
                        cursor = conn.cursor()
                        try:
                            salvar_transacao_buffer(conn, user_id, data_resgate, 'renda', 'Resgate da Reserva',
                                                    valor_liquido_resgate);
                            data_log = data_resgate.strftime('%Y-%m-%d %H:%M:%S');
                            # SQL trocou ? por %s
                            cursor.execute(
                                "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                (user_id, data_log, 'Resgate', 'Resgate para Buffer', -valor_bruto_resgate,
                                 -valor_liquido_resgate,
                                 impostos_pagos));
                            conn.commit()
                            st.success(
                                f"Resgate de {formatar_brl(valor_liquido_resgate)} (líquido) registrado com sucesso!");
                            st.rerun()
                        except (Exception, psycopg2.Error) as e:
                            conn.rollback();
                            st.error(f"Erro ao registrar resgate: {e}")
                        finally:
                            cursor.close()
    with tab3:
        st.subheader("Lançar Juros (Atualizar Saldo)");
        st.write(f"O saldo registrado no Diário é: **{formatar_brl(saldo_reserva_atual)}**");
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
                        cursor = conn.cursor()
                        try:
                            data_log = data_juros.strftime('%Y-%m-%d %H:%M:%S');
                            # SQL trocou ? por %s
                            cursor.execute(
                                "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                                (user_id, data_log, 'Juros', 'Rendimento da Aplicação', juros, juros, 0));
                            conn.commit()
                            st.success(f"Juros de {formatar_brl(juros)} lançados com sucesso!");
                            st.rerun()
                        except (Exception, psycopg2.Error) as e:
                            conn.rollback()
                            st.error(f"Erro ao lançar juros: {e}")
                        finally:
                            cursor.close()


# --- Página 4: Relatório Mensal ---
def pagina_relatorio_mensal(conn, user_id):
    st.title("📊 Relatório Mensal");
    cursor = conn.cursor()
    data_atual = datetime.now()
    ano_selecionado = st.sidebar.number_input("Ano", min_value=2020, max_value=data_atual.year + 5,
                                              value=data_atual.year)
    mes_selecionado_nome = st.sidebar.selectbox("Mês", options=MESES_BR, index=data_atual.month - 1)
    mes_selecionado_num = MESES_BR.index(mes_selecionado_nome) + 1
    chave_mes = f"{mes_selecionado_nome}_{ano_selecionado}";
    st.header(f"Exibindo relatórios para: {chave_mes.replace('_', ' ')}")
    try:
        num_dias = calendar.monthrange(ano_selecionado, mes_selecionado_num)[1];
        primeiro_dia_mes = datetime(ano_selecionado, mes_selecionado_num, 1);
        ultimo_dia_mes = (primeiro_dia_mes.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(seconds=1);
        data_limite_fim_mes = ultimo_dia_mes + timedelta(seconds=1)
    except Exception as e:
        st.error(f"Erro ao calcular datas: {e}");
        return
    dias_cols = [str(d) for d in range(1, num_dias + 1)]

    with st.expander("Tabela de Despesas do Mês (Grade Diária)"):
        # SQL trocou ? por %s
        cursor.execute("SELECT * FROM categorias_despesa WHERE user_id = %s ORDER BY nome", (user_id,));
        categorias_despesa_db = cursor.fetchall();
        categorias_index_despesa = [cat['nome'] for cat in categorias_despesa_db]
        df_despesa = pd.DataFrame(index=categorias_index_despesa, columns=dias_cols, data=0.0)
        # SQL trocou ? por %s
        cursor.execute(
            "SELECT data, categoria_nome, valor FROM log_buffer WHERE user_id = %s AND tipo = 'despesa' AND data >= %s AND data <= %s",
            (user_id, primeiro_dia_mes.strftime('%Y-%m-%d'), ultimo_dia_mes.strftime('%Y-%m-%d')));
        despesas_mes = cursor.fetchall()
        for despesa in despesas_mes:
            dia = str(despesa['data'].day)  # .day funciona em datas
            if despesa['categoria_nome'] in df_despesa.index and dia in df_despesa.columns: df_despesa.at[
                despesa['categoria_nome'], dia] += float(despesa['valor'])
        total_gasto_mes = df_despesa.sum().sum();
        df_despesa_formatado = df_despesa.map(lambda x: formatar_brl(x, para_tabela=True));
        st.dataframe(df_despesa_formatado, use_container_width=True)

    with st.expander("Tabela de Entradas do Mês (Grade Diária)"):
        # SQL trocou ? por %s
        cursor.execute("SELECT * FROM categorias_renda WHERE user_id = %s ORDER BY nome", (user_id,));
        categorias_renda_db = cursor.fetchall();
        categorias_index_renda = [cat['nome'] for cat in categorias_renda_db]
        # SQL trocou ? por %s
        cursor.execute(
            "SELECT DISTINCT categoria_nome FROM log_buffer WHERE user_id = %s AND tipo = 'renda' AND categoria_nome NOT IN (SELECT nome FROM categorias_renda WHERE user_id = %s)",
            (user_id, user_id));
        rendas_dinamicas = cursor.fetchall()
        for r in rendas_dinamicas:
            if r['categoria_nome'] not in categorias_index_renda: categorias_index_renda.append(r['categoria_nome'])
        df_renda = pd.DataFrame(index=categorias_index_renda, columns=dias_cols, data=0.0)
        # SQL trocou ? por %s
        cursor.execute(
            "SELECT data, categoria_nome, valor FROM log_buffer WHERE user_id = %s AND tipo = 'renda' AND data >= %s AND data <= %s",
            (user_id, primeiro_dia_mes.strftime('%Y-%m-%d'), ultimo_dia_mes.strftime('%Y-%m-%d')));
        rendas_mes = cursor.fetchall()
        for renda in rendas_mes:
            dia = str(renda['data'].day)
            if renda['categoria_nome'] in df_renda.index and dia in df_renda.columns: df_renda.at[
                renda['categoria_nome'], dia] += float(renda['valor'])
        total_entradas_mes = df_renda.sum().sum();
        df_renda_formatado = df_renda.map(lambda x: formatar_brl(x, para_tabela=True));
        st.dataframe(df_renda_formatado, use_container_width=True)

    saldo_buffer_inicio_mes = calcular_saldo_buffer(conn, user_id, data_limite=primeiro_dia_mes);
    saldo_buffer_fim_mes = calcular_saldo_buffer(conn, user_id, data_limite=data_limite_fim_mes)
    saldo_reserva_inicio_mes = calcular_saldo_reserva(conn, user_id, data_limite=primeiro_dia_mes);
    saldo_reserva_fim_mes = calcular_saldo_reserva(conn, user_id, data_limite=data_limite_fim_mes);
    juros_ganhos_mes = calcular_juros_mes(conn, user_id, primeiro_dia_mes, ultimo_dia_mes)

    st.subheader("Resumo Financeiro do Mês")
    try:
        labels_colunas = ['Buffer (Início)', 'Buffer (Fim)', 'Despesas (Total)', 'Reserva (Início)', 'Reserva (Fim)',
                          'Juros (Total)'];
        valores_colunas = [saldo_buffer_inicio_mes, saldo_buffer_fim_mes, total_gasto_mes, saldo_reserva_inicio_mes,
                           saldo_reserva_fim_mes, juros_ganhos_mes];
        cores_colunas = ['#1E90FF', '#1E90FF', '#FF7F50', '#66CDAA', '#66CDAA', '#FFD700']
        fig_resumo, ax_resumo = plt.subplots(figsize=(10, 5));
        bars = ax_resumo.bar(labels_colunas, valores_colunas, color=cores_colunas);
        ax_resumo.set_title(f'Resumo Financeiro ({chave_mes.replace("_", " ")})', fontsize=16, fontweight='bold',
                            color='#333333');
        ax_resumo.set_ylabel('Valor (R$)', fontsize=12, color='#555555');
        ax_resumo.grid(axis='y', linestyle='--', alpha=0.7);
        ax_resumo.set_frame_on(False)
        # Adiciona verificação se max(valores_colunas) > 0
        max_val_resumo = max(valores_colunas) if max(valores_colunas) > 0 else 1
        for bar in bars: yval = bar.get_height(); ax_resumo.text(bar.get_x() + bar.get_width() / 2.0,
                                                                 yval + (max_val_resumo * 0.01),
                                                                 formatar_brl(yval), va='bottom', ha='center',
                                                                 fontsize=10, fontweight='bold')
        st.pyplot(fig_resumo)
    except Exception as e:
        st.error(f"Erro ao gerar gráfico de resumo: {e}")

    col_graf1, col_graf2 = st.columns(2)
    with col_graf1:
        st.subheader("Composição das Despesas")
        labels_donut = [];
        valores_donut = [];
        cores_donut = []
        mapa_cores = {cat['nome']: cat['cor'] for cat in categorias_despesa_db if cat['cor']}

        somas_mes_donut_series = df_despesa.sum(axis=1)
        somas_mes_donut = somas_mes_donut_series.groupby(level=0).sum()

        for categoria, valor in somas_mes_donut.items():
            if valor > 0:
                labels_donut.append(f"{categoria} ({formatar_brl(valor)})");
                valores_donut.append(valor)
                cores_donut.append(mapa_cores.get(categoria, get_random_hex_color()))
        if sum(valores_donut) > 0:
            fig_donut, ax_donut = plt.subplots(figsize=(6, 4));
            wedges, texts, autotexts = ax_donut.pie(valores_donut, autopct='%1.1f%%', startangle=90, pctdistance=0.85,
                                                    colors=cores_donut)
            centre_circle = plt.Circle((0, 0), 0.70, fc='white');
            ax_donut.add_artist(centre_circle);
            ax_donut.axis('equal')
            st.pyplot(fig_donut)
            st.dataframe(pd.DataFrame({'Categoria': [l.split(' (')[0] for l in labels_donut],
                                       'Valor': [l.split(' (')[1].replace(')', '') for l in labels_donut]}),
                         use_container_width=True)
        else:
            st.info("Nenhuma despesa registrada neste mês para o gráfico de pizza.")
    with col_graf2:
        st.subheader("Orçamento vs. Gasto")
        orcamento_data = []

        somas_mes_series = df_despesa.sum(axis=1)
        somas_mes = somas_mes_series.groupby(level=0).sum()

        for cat in categorias_despesa_db:
            if cat["tipo"] == "cartao": continue
            orcamento = float(cat["orcamento"]) if cat["orcamento"] is not None else 0.0
            gasto = float(somas_mes.get(cat['nome'], 0.0))
            if orcamento > 0 or gasto > 0: orcamento_data.append(
                {"Categoria": cat['nome'], "Orçamento": orcamento, "Gasto": gasto, "Restante": orcamento - gasto,
                 "Cor": cat['cor'] or get_random_hex_color()})
        if orcamento_data:
            df_orcamento = pd.DataFrame(orcamento_data);

            df_orcamento_agrupado = df_orcamento.groupby("Categoria").agg({
                "Orçamento": "sum",
                "Gasto": "sum",
                "Cor": "first"
            }).reset_index()

            fig_orc, ax_orc = plt.subplots(figsize=(6, 4));
            x_pos = range(len(df_orcamento_agrupado['Categoria']));
            width = 0.4
            ax_orc.bar([x - width / 2 for x in x_pos], df_orcamento_agrupado['Orçamento'], width=width,
                       label='Orçamento (Meta)',
                       color='#CCCCCC')
            cores_gasto = [cat['Cor'] for _, cat in df_orcamento_agrupado.iterrows()]
            ax_orc.bar([x + width / 2 for x in x_pos], df_orcamento_agrupado['Gasto'], width=width, label='Gasto Real',
                       color=cores_gasto)
            ax_orc.set_ylabel('Valor (R$)', fontsize=10);
            ax_orc.set_xticks(x_pos);
            ax_orc.set_xticklabels(df_orcamento_agrupado['Categoria'], rotation=45, ha='right');
            ax_orc.legend();
            ax_orc.grid(axis='y', linestyle='--', alpha=0.7);
            ax_orc.set_frame_on(False);
            plt.tight_layout()
            st.pyplot(fig_orc)
        else:
            st.info("Nenhum orçamento definido ou gasto registrado.")

    st.subheader("Evolução da Reserva (Investimento)")
    try:
        # SQL trocou ? por %s
        cursor.execute("SELECT data, valor_liquido FROM log_reserva WHERE user_id = %s ORDER BY data ASC", (user_id,))
        log_reserva_raw = cursor.fetchall()
        if not log_reserva_raw:
            st.info("Nenhum dado na Reserva para exibir um gráfico.")
        else:
            df_log_reserva = pd.DataFrame([dict(row) for row in log_reserva_raw])
            df_log_reserva['data'] = pd.to_datetime(df_log_reserva['data'])
            df_log_reserva = df_log_reserva.sort_values(by='data')
            df_log_reserva['Saldo Acumulado'] = df_log_reserva['valor_liquido'].cumsum().astype(float)

            fig_reserva, ax_reserva = plt.subplots(figsize=(10, 5))
            ax_reserva.plot(df_log_reserva['data'], df_log_reserva['Saldo Acumulado'], marker='o', linestyle='-',
                            color='#1E90FF')
            ax_reserva.set_title('Evolução da Reserva (Patrimônio)', fontsize=16, fontweight='bold', color='#333333')
            ax_reserva.set_ylabel('Saldo Acumulado (R$)', fontsize=12, color='#555555')
            ax_reserva.set_xlabel('Data', fontsize=12, color='#555555')
            ax_reserva.grid(True, linestyle='--', alpha=0.7)
            ax_reserva.set_frame_on(False)
            st.pyplot(fig_reserva)
    except Exception as e:
        st.error(f"Erro ao gerar gráfico de evolução da reserva: {e}")

    cursor.close()


# --- Página 5: Relatório Anual ---
def pagina_relatorio_anual(conn, user_id):
    st.title("🗓️ Relatório Anual");
    cursor = conn.cursor()
    ano_atual = datetime.now().year;
    ano_input = st.sidebar.number_input("Ano para Análise", min_value=2020, max_value=ano_atual + 5, value=ano_atual);
    st.header(f"Exibindo relatório anual para: {ano_input}")

    st.subheader(f"Matriz de Gastos Anual - {ano_input}")
    try:
        # SQL trocou ? por %s
        cursor.execute("SELECT nome, cor FROM categorias_despesa WHERE user_id = %s ORDER BY nome", (user_id,));
        categorias_db = cursor.fetchall()
        # SQL trocou ? por %s
        # strftime('%%Y', data) -> TO_CHAR(data, 'YYYY') para PostgreSQL
        cursor.execute(
            "SELECT DISTINCT categoria_nome FROM log_buffer WHERE user_id = %s AND tipo = 'despesa' AND TO_CHAR(data, 'YYYY') = %s AND categoria_nome NOT IN (SELECT nome FROM categorias_despesa WHERE user_id = %s)",
            (user_id, str(ano_input), user_id));
        categorias_dinamicas = cursor.fetchall()

        lista_categorias_raw = [cat['nome'] for cat in categorias_db] + [cat['categoria_nome'] for cat in
                                                                         categorias_dinamicas]
        lista_categorias = sorted(list(set(lista_categorias_raw)))

        df_matriz = pd.DataFrame(index=lista_categorias, columns=MESES_BR, data=0.0)

        for mes_index, mes_nome in enumerate(MESES_BR):
            mes_num = mes_index + 1
            primeiro_dia_mes = datetime(ano_input, mes_num, 1);
            data_limite_fim_mes = (primeiro_dia_mes.replace(day=28) + timedelta(days=4)).replace(day=1)
            # SQL trocou ? por %s
            query = "SELECT categoria_nome, SUM(valor) as total_mes FROM log_buffer WHERE user_id = %s AND tipo = 'despesa' AND data >= %s AND data < %s GROUP BY categoria_nome"
            cursor.execute(query,
                           (user_id, primeiro_dia_mes.strftime('%Y-%m-%d'), data_limite_fim_mes.strftime('%Y-%m-%d')));
            gastos_do_mes = cursor.fetchall()
            for gasto in gastos_do_mes:
                if gasto['categoria_nome'] in df_matriz.index: df_matriz.at[gasto['categoria_nome'], mes_nome] += float(
                    gasto['total_mes'])

        df_matriz_agrupada = df_matriz.groupby(level=0).sum()

        df_matriz_agrupada['Total Anual'] = df_matriz_agrupada.sum(axis=1);
        df_matriz_agrupada.loc['Total Mensal'] = df_matriz_agrupada.sum(axis=0)
        df_matriz_formatada = df_matriz_agrupada.map(lambda x: formatar_brl(x, para_tabela=True));
        st.dataframe(df_matriz_formatada, use_container_width=True)
    except Exception as e:
        st.error(f"Erro ao gerar Matriz de Gastos: {e}")

    st.markdown("---")

    dados_anuais = []
    for mes_index, mes_nome in enumerate(MESES_BR):
        mes_num = mes_index + 1;
        primeiro_dia_mes = datetime(ano_input, mes_num, 1);
        data_limite_fim_mes = (primeiro_dia_mes.replace(day=28) + timedelta(days=4)).replace(day=1)
        total_despesas_mes = df_matriz_agrupada.at['Total Mensal', mes_nome]

        saldo_buffer_fim_mes = calcular_saldo_buffer(conn, user_id, data_limite=data_limite_fim_mes)
        dados_anuais.append(
            {'Mês': mes_nome, 'Total Despesas': total_despesas_mes, 'Saldo Final Buffer': saldo_buffer_fim_mes})

    df_anual = pd.DataFrame(dados_anuais);
    st.subheader(f"Fluxo de Caixa Anual do Buffer - {ano_input}")
    try:
        fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(14, 10), sharex=True)
        ax1.bar(df_anual['Mês'], df_anual['Total Despesas'], color='#FF7F50');
        ax1.set_title('Despesas Mensais', fontsize=16, pad=10);
        ax1.set_ylabel('Total Despesas (R$)', fontsize=12);
        ax1.grid(axis='y', linestyle='--', alpha=0.7);
        ax1.set_frame_on(False)
        for i, valor in enumerate(df_anual['Total Despesas']):
            if valor > 0: ax1.text(i, valor, formatar_brl(valor), ha='center', va='bottom', fontsize=9)
        ax2.bar(df_anual['Mês'], df_anual['Saldo Final Buffer'], color='#1E90FF');
        ax2.set_title('Saldo Final do Buffer (Cumulativo)', fontsize=16, pad=10);
        ax2.set_ylabel('Saldo Final (R$)', fontsize=12);
        ax2.grid(axis='y', linestyle='--', alpha=0.7);
        ax2.set_frame_on(False);
        ax2.axhline(0, color='red', linestyle='--', linewidth=1)
        for i, valor in enumerate(df_anual['Saldo Final Buffer']): ax2.text(i, valor, formatar_brl(valor), ha='center',
                                                                            va='bottom', fontsize=9)
        plt.xlabel('Mês', fontsize=12);
        plt.tight_layout(pad=3.0);
        st.pyplot(fig)
    except Exception as e_graf:
        st.error(f"Erro ao gerar gráfico anual: {e_graf}")
    st.subheader(f"Dados Anuais (Buffer) - {ano_input}");
    df_anual_formatado = df_anual.copy()
    df_anual_formatado['Total Despesas'] = df_anual_formatado['Total Despesas'].apply(lambda x: formatar_brl(x))
    df_anual_formatado['Saldo Final Buffer'] = df_anual_formatado['Saldo Final Buffer'].apply(lambda x: formatar_brl(x))
    st.dataframe(df_anual_formatado, use_container_width=True)

    cursor.close()


# --- Página 6: Configurações ---
def pagina_configuracoes(conn, user_id):
    st.title("⚙️ Configurações e Ferramentas");
    st.info("Use estas ferramentas para manter seu diário atualizado e seguro.")

    tab1, tab2, tab3, tab4 = st.tabs(
        ["Gerenciar Categorias", "Reconciliar Saldos", "Backup / Restauração", "Arquivar Ano Anterior"])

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
                            cursor = conn.cursor()
                            try:
                                # SQL trocou ? por %s
                                cursor.execute(
                                    "INSERT INTO categorias_despesa (user_id, nome, tipo, orcamento, vencimento, cor) VALUES (%s, %s, %s, %s, %s, %s)",
                                    (user_id, nome_categoria, tipo, orcamento, vencimento, cor));
                                conn.commit();
                                st.success(f"Categoria '{nome_categoria}' (Tipo: {tipo}) adicionada!");
                                st.rerun()
                            except (Exception, psycopg2.Error) as e:
                                conn.rollback()
                                if "unique constraint" in str(e).lower() or "duplicate key" in str(e).lower():
                                    st.error(f"Erro: A categoria '{nome_categoria}' já existe para este usuário.")
                                else:
                                    st.error(f"Erro ao salvar: {e}")
                            finally:
                                cursor.close()
            with col2:
                with st.form("form_add_renda"):
                    st.write("**Nova Categoria de Renda**");
                    nome_entrada = st.text_input("Nome da nova RENDA");
                    submit_renda = st.form_submit_button("Adicionar Renda")
                    if submit_renda:
                        if not nome_entrada:
                            st.error("O nome da renda não pode estar vazio.")
                        else:
                            cursor = conn.cursor()
                            try:
                                # SQL trocou ? por %s
                                cursor.execute("INSERT INTO categorias_renda (user_id, nome) VALUES (%s, %s)",
                                               (user_id, nome_entrada));
                                conn.commit()
                                st.success(f"Categoria de renda '{nome_entrada}' adicionada!");
                                st.rerun()
                            except (Exception, psycopg2.Error) as e:
                                conn.rollback()
                                if "unique constraint" in str(e).lower() or "duplicate key" in str(e).lower():
                                    st.error(f"Erro: A categoria '{nome_entrada}' já existe para este usuário.")
                                else:
                                    st.error(f"Erro ao salvar: {e}")
                            finally:
                                cursor.close()

        st.markdown("---");
        st.subheader("Editar Categorias de Despesa Existentes (V6.2)")
        cursor = conn.cursor();
        # SQL trocou ? por %s
        cursor.execute("SELECT * FROM categorias_despesa WHERE user_id = %s AND tipo != 'cartao' ORDER BY nome",
                       (user_id,));
        categorias_db = cursor.fetchall()
        cursor.close()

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
                        cursor = conn.cursor()
                        try:
                            # SQL trocou ? por %s
                            cursor.execute(
                                "UPDATE categorias_despesa SET orcamento = %s, cor = %s, vencimento = %s WHERE id = %s AND user_id = %s",
                                (novo_orcamento, nova_cor, novo_vencimento, cat['id'], user_id));
                            conn.commit()
                            st.success(f"Categoria '{cat['nome']}' atualizada!");
                            st.rerun()
                        except (Exception, psycopg2.Error) as e:
                            conn.rollback()
                            st.error(f"Erro ao atualizar '{cat['nome']}': {e}")
                        finally:
                            cursor.close()
    with tab2:
        st.subheader("Reconciliar Saldos (Corrigir Esquecimentos)");
        st.write("Se o saldo do app não bate com o do seu banco, ajuste-o aqui.")
        st.markdown("---");
        st.write("**1. Reconciliação do Buffer (Conta Corrente)**");
        saldo_calculado_buffer = calcular_saldo_buffer(conn, user_id)
        st.markdown(f"O Diário calcula que seu Saldo Buffer é: **{formatar_brl(saldo_calculado_buffer)}**")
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
                        st.success(
                            f"Lançada uma DESPESA de ajuste de {formatar_brl(abs(diferenca_buffer))} no Buffer.");
                        st.rerun()
                except (Exception, psycopg2.Error) as e:
                    st.error(f"Erro ao reconciliar Buffer: {e}")
        st.markdown("---");
        st.write("**2. Reconciliação da Reserva (Investimento)**");
        saldo_calculado_reserva = calcular_saldo_reserva(conn, user_id)
        st.markdown(f"O Diário calcula que seu Saldo Reserva é: **{formatar_brl(saldo_calculado_reserva)}**")
        saldo_real_reserva = st.number_input("Qual é o seu saldo REAL da Reserva (no seu app do banco)?",
                                             value=saldo_calculado_reserva, format="%.2f")
        if st.button("Reconciliar Reserva"):
            diferenca_reserva = saldo_real_reserva - saldo_calculado_reserva
            if abs(diferenca_reserva) < 0.01:
                st.success("Saldo da Reserva já está correto.")
            else:
                cursor = conn.cursor()
                try:
                    data_log = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
                    if diferenca_reserva > 0:
                        tipo = "Juros";
                        categoria = "Ajuste de Saldo (Juros)";
                        valor_bruto = diferenca_reserva;
                        valor_liquido = diferenca_reserva;
                        impostos = 0;
                        st.success(f"Lançado um AJUSTE (Juros) de {formatar_brl(diferenca_reserva)} na Reserva.")
                    else:
                        tipo = "Resgate";
                        categoria = "Ajuste de Saldo (Resgate)";
                        valor_bruto = diferenca_reserva;
                        valor_liquido = diferenca_reserva;
                        impostos = 0;
                        st.success(f"Lançado um AJUSTE (Resgate) de {formatar_brl(diferenca_reserva)} na Reserva.")

                    # SQL trocou ? por %s
                    cursor.execute(
                        "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                        (user_id, data_log, tipo, categoria, valor_bruto, valor_liquido, impostos));
                    conn.commit();
                    st.rerun()
                except (Exception, psycopg2.Error) as e:
                    conn.rollback()
                    st.error(f"Erro ao reconciliar Reserva: {e}")
                finally:
                    cursor.close()
    with tab3:
        st.subheader("Backup e Restauração");
        st.write("Cria um backup .zip contendo o script do app.")
        st.info("Nota: O backup do banco de dados agora é gerenciado pelo seu provedor de nuvem (ex: Neon).")
        if st.button("Criar Backup do Script"):
            data_backup = datetime.now().strftime("%Y-%m-%d_%H%M%S");
            nome_zip = f"backup_script_{st.session_state.username}_{data_backup}.zip"
            try:
                # O app no Streamlit Cloud talvez não tenha permissão de escrita
                # Mas se tiver, isso funciona.
                with zipfile.ZipFile(nome_zip, 'w', zipfile.ZIP_DEFLATED) as zipf:
                    # Tenta encontrar o script
                    if os.path.exists(ARQUIVO_SCRIPT):
                        zipf.write(ARQUIVO_SCRIPT);
                        st.success(f"Script '{ARQUIVO_SCRIPT}' adicionado ao backup.")
                    else:
                        st.warning(f"Não foi possível localizar o arquivo {ARQUIVO_SCRIPT} para backup.")

                st.success(f"Backup '{nome_zip}' criado com sucesso!")
                # Oferece o download se possível
                with open(nome_zip, "rb") as fp:
                    st.download_button(
                        label="Baixar Backup do Script",
                        data=fp,
                        file_name=nome_zip,
                        mime="application/zip"
                    )
            except Exception as e:
                st.error(f"Erro ao criar backup: {e}")

        st.markdown("---");
        st.subheader("Restaurar Script");
        st.warning(
            "A funcionalidade de restaurar (upload) não é suportada diretamente no Streamlit Cloud. Você deve atualizar o app via GitHub.")

    # --- Aba 4: Arquivar Ano Anterior (Lógica V6.2) ---
    with tab4:
        st.subheader("Fechar e Arquivar o Ano Anterior");
        st.warning(
            "PERIGO: Esta é uma ação avançada e irreversível. Faça um BACKUP do seu banco de dados na nuvem (ex: no painel do Neon) antes de continuar.")

        ano_atual = datetime.now().year
        ano_para_fechar = st.number_input(f"Qual ano você deseja fechar e arquivar? (Ex: {ano_atual - 1})",
                                          min_value=2020, max_value=ano_atual - 1, value=ano_atual - 1, step=1,
                                          format="%d")

        confirm_text_archive = st.text_input(f"Para confirmar, digite 'FECHAR {ano_para_fechar}':")

        if st.button("Arquivar Ano Selecionado"):
            if confirm_text_archive != f"FECHAR {ano_para_fechar}":
                st.error("Confirmação falhou. Arquivamento cancelado.")
            else:
                cursor = conn.cursor()
                try:
                    with st.spinner(f"Arquivando ano {ano_para_fechar}... Isso pode levar um momento..."):
                        data_limite_fim_ano = datetime(ano_para_fechar + 1, 1, 1)
                        saldo_final_buffer = calcular_saldo_buffer(conn, user_id, data_limite=data_limite_fim_ano)
                        saldo_final_reserva = calcular_saldo_reserva(conn, user_id, data_limite=data_limite_fim_ano)
                        st.write(
                            f"Saldo Final do Buffer em 31/12/{ano_para_fechar}: {formatar_brl(saldo_final_buffer)}")
                        st.write(
                            f"Saldo Final da Reserva em 31/12/{ano_para_fechar}: {formatar_brl(saldo_final_reserva)}")

                        ano_str = str(ano_para_fechar)

                        st.write("Copiando dados para o arquivo morto...")
                        # SQL trocou ? por %s (e strftime por TO_CHAR para PostgreSQL)
                        cursor.execute(
                            f"INSERT INTO log_buffer_arquivado SELECT * FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s",
                            (user_id, ano_str))
                        cursor.execute(
                            f"INSERT INTO log_itens_arquivado SELECT * FROM log_itens WHERE user_id = %s AND id_transacao_buffer IN (SELECT id FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s)",
                            (user_id, user_id, ano_str))
                        cursor.execute(
                            f"INSERT INTO log_reserva_arquivado SELECT * FROM log_reserva WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s",
                            (user_id, ano_str))
                        cursor.execute(
                            f"INSERT INTO log_cartao_arquivado SELECT * FROM log_cartao WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s AND valor_total <= valor_pago",
                            (user_id, ano_str))

                        st.write("Limpando dados antigos das tabelas ativas...")
                        cursor.execute(
                            f"DELETE FROM log_itens WHERE user_id = %s AND id_transacao_buffer IN (SELECT id FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s)",
                            (user_id, user_id, ano_str))
                        cursor.execute(f"DELETE FROM log_buffer WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s",
                                       (user_id, ano_str))
                        cursor.execute(f"DELETE FROM log_reserva WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s",
                                       (user_id, ano_str))
                        cursor.execute(
                            f"DELETE FROM log_cartao WHERE user_id = %s AND TO_CHAR(data, 'YYYY') = %s AND valor_total <= valor_pago",
                            (user_id, ano_str))

                        st.write("Atualizando saldos iniciais...")
                        salvar_configuracao_no_db(conn, user_id, "buffer_inicial",
                                                  valor_numerico=saldo_final_buffer)
                        salvar_configuracao_no_db(conn, user_id, "reserva_inicial",
                                                  valor_numerico=saldo_final_reserva)

                        data_log_novo = (data_limite_fim_ano + timedelta(seconds=1)).strftime('%Y-%m-%d %H:%M:%S')
                        # SQL trocou ? por %s
                        cursor.execute(
                            "INSERT INTO log_reserva (user_id, data, tipo, categoria, valor_bruto, valor_liquido, impostos) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                            (user_id, data_log_novo, 'Aporte', 'Saldo Inicial (Pós-Arquivamento)',
                             saldo_final_reserva, saldo_final_reserva, 0))

                        conn.commit()
                        st.success(f"\nSucesso! Ano {ano_para_fechar} foi fechado e arquivado.")
                        st.warning("O aplicativo será recarregado para refletir os novos saldos.")
                        st.rerun()

                except (Exception, psycopg2.Error) as e:
                    conn.rollback()
                    st.error(f"--- ERRO FATAL AO ARQUIVAR ---: {e}")
                    st.error(
                        "A operação foi revertida. Seus dados estão seguros. RESTAURE O BACKUP MAIS RECENTE se notar inconsistências.")
                finally:
                    cursor.close()


# --- ESTRUTURA PRINCIPAL DO APP ---
def main():
    """Função principal que orquestra o programa."""

    st.set_page_config(page_title="Diário Financeiro", layout="wide")

    # Verifica se o segredo do banco de dados está configurado
    if "database_url" not in st.secrets:
        st.error("Erro Crítico: A URL do banco de dados não foi configurada nos Segredos (Secrets) do Streamlit.")
        st.info("Por favor, adicione um Segredo chamado 'database_url' com a sua URL de conexão do PostgreSQL (Neon).")
        st.code("""
# Exemplo do que colocar nos Segredos do Streamlit:
[database]
database_url="postgres://user:password@host/dbname"
""")
        st.stop()

    conn = get_db_connection()

    # --- LÓGICA DE LOGIN / REGISTRO ---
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

    # --- O APLICATIVO PRINCIPAL (SÓ MOSTRA SE LOGADO) ---
    else:
        if st.session_state.primeiro_login == 1:
            pagina_setup_inicial(conn, st.session_state.user_id)
        else:
            st.sidebar.title(f"Diário Financeiro (V7.0)")
            st.sidebar.write(f"Usuário: **{st.session_state.username}**")
            if st.sidebar.button("Sair (Logout)"):
                st.session_state.logged_in = False;
                st.session_state.user_id = None;
                st.session_state.username = None;
                st.session_state.primeiro_login = 0
                # Limpa o cache da conexão ao sair
                st.cache_resource.clear()
                st.rerun()

            st.sidebar.write("---")

            saldo_buffer = calcular_saldo_buffer(conn, st.session_state.user_id)
            saldo_reserva = calcular_saldo_reserva(conn, st.session_state.user_id)
            lim_total, fat_aberta, lim_disp = calcular_saldos_cartao(conn, st.session_state.user_id)

            st.sidebar.write("**Saldo Buffer**")
            st.sidebar.markdown(formatar_brl_sidebar_html(saldo_buffer), unsafe_allow_html=True)
            st.sidebar.write("**Saldo Reserva**")
            st.sidebar.markdown(formatar_brl_sidebar_html(saldo_reserva), unsafe_allow_html=True)
            st.sidebar.write("**Patrimônio Total**")
            patrimonio_total = saldo_buffer + saldo_reserva
            st.sidebar.markdown(formatar_brl_sidebar_html(patrimonio_total), unsafe_allow_html=True)
            st.sidebar.write("---")
            st.sidebar.write("**Limite Disponível Cartão**")
            st.sidebar.markdown(formatar_brl_sidebar_html(lim_disp), unsafe_allow_html=True)
            st.sidebar.write("**Dívida Cartão (Fatura Aberta)**")
            st.sidebar.markdown(formatar_brl_sidebar_html(-fat_aberta), unsafe_allow_html=True)
            st.sidebar.write("---")

            paginas = {
                "Lançamentos Diários": {"funcao": pagina_lancamentos, "emoji": "💸"},
                "Gerenciar Cartão de Crédito": {"funcao": pagina_cartao_credito, "emoji": "💳"},
                "Gerenciar Reserva": {"funcao": pagina_reserva, "emoji": "📈"},
                "Relatório Mensal": {"funcao": pagina_relatorio_mensal, "emoji": "📊"},
                "Relatório Anual": {"funcao": pagina_relatorio_anual, "emoji": "🗓️"},
                "Configurações": {"funcao": pagina_configuracoes, "emoji": "⚙️"}
            }
            pagina_selecionada = st.sidebar.radio("Navegação Principal", paginas.keys(),
                                                  format_func=lambda x: f"{paginas[x]['emoji']} {x}")

            funcao_da_pagina = paginas[pagina_selecionada]["funcao"]
            if funcao_da_pagina:
                funcao_da_pagina(conn, st.session_state.user_id)


# --- Ponto de Entrada do Script ---
if __name__ == "__main__":
    main()

