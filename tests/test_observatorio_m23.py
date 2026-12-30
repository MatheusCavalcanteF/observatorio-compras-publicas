"""Medição 23: tribunais de contas e Querido Diário, com dados inventados, e o resultado versionado. Sem rede."""
import copy
import csv
import io
import json
import re
import socket
import traceback
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from investigacao import m23_tribunais_e_controle as m23
from investigacao.coleta import Coletor, carregar_catalogo
from investigacao.comum import PASTA_RESULTADOS
from observatorio import classificar, licitacon, servicos
from observatorio import sancoes as s
from observatorio.referencias import ler_manifesto
from tests.compressao import FORA_DO_CONTRATO, conferir_recusa, recomprimir
from tests.ficticio import CPF, DISTRIBUIDORA, NOMES_SECRETOS, PALAVRAS_SECRETAS
from tests.test_observatorio_licitacon import item, licitacao, zipar
from tests.test_observatorio_sancoes import arquivo as arquivo_do_ceis
from tests.test_observatorio_sancoes import linha as sancao

RESULTADO = PASTA_RESULTADOS / "m23_tribunais_e_controle.json"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def limpo(conteudo) -> bool:
    texto = json.dumps(conteudo, ensure_ascii=False)
    return CPF not in texto and DISTRIBUIDORA not in texto and "MODELO" not in texto and not any(p in texto.upper() for p in PALAVRAS_SECRETAS)


# ---------- a trava ----------

@pytest.mark.parametrize("texto, para", [
    *((f"cpf {numero}", True) for numero in ("000.999.888 - 77", "000.999.888–77", "000. 999. 888-77", "000.999.888/77", "000999888-77")),
    ("R$ 123.456.789,09", False), ("220/380/440 60 HZ", False), ("de 2026-01-31 a 28/02/2026", False),
    ("nada demais", False), (f"x {CPF} x", True), ("cpf de quem não está nos arquivos: 00099988877", True), (f"doc {DISTRIBUIDORA}", True),
    (f"doc {DISTRIBUIDORA[:2]}.{DISTRIBUIDORA[2:5]}.{DISTRIBUIDORA[5:8]}/{DISTRIBUIDORA[8:12]}-{DISTRIBUIDORA[12:]}", True),
    (f"https://exemplo/{DISTRIBUIDORA}/y", True), (f"CNPJ{DISTRIBUIDORA}", True), ("de joao de exemplo", True), ("de João de Exemplo", True),
    (f"de {NOMES_SECRETOS['pf'].lower()}.", True), (f"X{NOMES_SECRETOS['pf']}", False), ("https://exemplo/licitacon/a", False), ("ANA", False)])
def test_trava_para_com_nome_ou_documento_inteiro(texto, para):
    pessoas = m23.Pessoas()
    for documento, nome in ((CPF, NOMES_SECRETOS["pf"]), (DISTRIBUIDORA, "DISTRIBUIDORA  MODELO LTDA"), ("", ""), ("1", "ANA"), ("3", "João  de Exemplo"), ("2", "Licitacon")):
        pessoas.anotar(documento, nome)
    if not para:
        return pessoas.conferir(texto)
    with pytest.raises(m23.MedicaoParada) as erro:
        pessoas.conferir(texto)
    assert limpo(str(erro.value))


# ---------- TCE-SP ----------

def despesa(evento="Empenhado", credor=f"CNPJ - PESSOA JURÍDICA - {DISTRIBUIDORA}", nome="DISTRIBUIDORA MODELO LTDA") -> dict:
    return {"orgao": "PREFEITURA", "mes": "Março", "evento": evento, "nr_empenho": "1-2025", "id_fornecedor": credor, "nm_fornecedor": nome,
            "dt_emissao_despesa": "01/03/2025", "vl_despesa": "10,00"}


def test_despesas_em_contagens():
    pessoas = m23.Pessoas()
    de_pessoa = despesa(credor="PESSOA FÍSICA - 111222", nome=NOMES_SECRETOS["pf"])
    dados = m23.descrever_despesas({"a": [despesa(), despesa("Valor Pago")], "b": [de_pessoa]}, pessoas)
    assert (dados["linhas"], dados["municipios"], dados["parcela_de_pessoa_fisica"], dados["pessoa_fisica_com_nome"]) == (3, 2, 0.3333, 1)
    assert dados["identificador_do_credor"] == {
        "CNPJ - PESSOA JURÍDICA, 14 posições, só algarismos": 2, "PESSOA FÍSICA, 6 posições, só algarismos": 1}
    assert limpo(dados) and NOMES_SECRETOS["pf"] in pessoas.nomes


COLUNAS_DE_SP = ["Município", "Entidade", "Código da Licitação", "Descrição do objeto contratado", "Produto (item)",
                 "Quantidade do objeto contratado (item)", "Valor unitário orçamento estimativo item", "Quantidade orçamento estimativo item",
                 "CNPJ do participante candidato",
                 "Nome do participante candidato", "Resultado da Habilitação", "Valor da Proposta"]


def zip_de_sp(pasta: Path, colunas, linhas) -> Path:
    saida = io.StringIO(newline="")
    csv.writer(saida, delimiter=";").writerows([colunas, *linhas])
    caminho = pasta / "sp.zip"
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as pacote:
        pacote.writestr("sp.csv", saida.getvalue())
    return caminho


def test_licitacoes_dizem_a_que_o_valor_da_proposta_se_refere(tmp_path):
    def linha(proposta, resultado=m23.VENCEDOR, quantidade="10,0", produto="ARROZ", documento=DISTRIBUIDORA):
        return ["Exemplo", "PREFEITURA", "1", "x", produto, quantidade, "1.000,00", quantidade, documento, "DISTRIBUIDORA MODELO LTDA",
                resultado, proposta]
    linhas = [linha("900,00"), linha("9.500,00", produto="FEIJAO"), linha("300.000,00"), linha("11.000,00"), linha("900,00", quantidade="2,0"),
              linha("900,00", "Classificado"), linha("", documento="")]
    pessoas = m23.Pessoas()
    dados = m23.descrever_licitacoes(zip_de_sp(tmp_path, COLUNAS_DE_SP, linhas), pessoas)
    assert (dados["linhas"], dados["licitacoes"], dados["itens_distintos"]) == (7, 1, 3)
    assert dados["parcela_vazia_por_coluna"] == {"CNPJ do participante candidato": 0.1429, "Valor da Proposta": 0.1429}
    assert dados["valor_da_proposta_vencedora"] == {
        "linhas_de_vencedor": 6, "com_orcamento_do_item_e_quantidade_de_5_ou_mais": 4, "perto_do_unitario_orcado": 0.25, "perto_do_total_orcado": 0.5,
        "longe_dos_dois": 0.25}
    assert limpo(dados) and DISTRIBUIDORA in pessoas.documentos


def test_ajustes(tmp_path):
    colunas = ["Código do Ajuste", "CNPJ da empresa contratada", "Nome da empresa contratada"]
    linhas = [["1", DISTRIBUIDORA, "DISTRIBUIDORA MODELO LTDA"]] * 2 + [["2", "", ""]]
    dados = m23.descrever_ajustes(zip_de_sp(tmp_path, colunas, linhas), m23.Pessoas())
    assert (dados["linhas"], dados["contratos"]) == (3, 2) and limpo(dados)


@pytest.mark.parametrize("texto, valor", [
    ("12,50", 12.5), ("1.234,56", 1234.56), ("1.234.567", 1234567.0), ("1234,5", 1234.5), ("12", 12.0), (" 0,00 ", 0.0), ("-5,00", -5.0), ("", None),
    ("  ", None)])
def test_valor_no_padrao_brasileiro(texto, valor):
    assert m23._valor(texto) == valor


@pytest.mark.parametrize("texto", [
    "12.50", "1.23,4", "1234.567,00", "1,234.56", "12,", ",5", "nan", "inf", "-inf", "1e5", "1_000", "٣", "R$ 12,50", "9" * 400, CPF, "111.222.333" + "-44",
    f"12,50 {NOMES_SECRETOS['pf']}"])
def test_valor_fora_do_padrao_para_sem_mostrar_o_conteudo(texto):
    with pytest.raises(m23.MedicaoParada) as erro:
        m23._valor(texto, "sp.zip, linha 2, Valor da Proposta")
    assert str(erro.value) == "sp.zip, linha 2, Valor da Proposta: não é um número com vírgula decimal"
    assert texto not in "".join(traceback.format_exception(erro.value))


def test_valor_invalido_diz_a_linha_e_a_coluna(tmp_path):
    linha = ["Exemplo", "PREFEITURA", "1", "x", "ARROZ", "10,0", "1.000,00", "10,0", DISTRIBUIDORA, "x", m23.VENCEDOR, "900,00"]
    trocada = [*linha[:-1], f"{CPF} {NOMES_SECRETOS['pf']}"]
    with pytest.raises(m23.MedicaoParada, match="^sp.zip, linha 3, Valor da Proposta: ") as erro:
        m23.descrever_licitacoes(zip_de_sp(tmp_path, COLUNAS_DE_SP, [linha, trocada]), m23.Pessoas())
    assert limpo("".join(traceback.format_exception(erro.value)))


def _com_senha(caminho: Path) -> Path:
    """Liga, no cabeçalho de cada membro, o bit que diz que ele tem senha."""
    corpo = bytearray(caminho.read_bytes())
    for assinatura, posicao in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        inicio = -1
        while (inicio := corpo.find(assinatura, inicio + 1)) >= 0:
            corpo[inicio + posicao] |= 1
    caminho.write_bytes(corpo)
    return caminho


def test_zip_de_sp_com_senha_grande_demais_ou_estragado(tmp_path, monkeypatch):
    colunas = ["Código do Ajuste", "CNPJ da empresa contratada", "Nome da empresa contratada"]
    ler = lambda caminho: m23.descrever_ajustes(caminho, m23.Pessoas())
    with pytest.raises(m23.MedicaoParada, match="tem senha"):
        ler(_com_senha(zip_de_sp(tmp_path, colunas, [])))
    caminho = zip_de_sp(tmp_path, colunas, [["1", DISTRIBUIDORA, "x"]])
    with monkeypatch.context() as troca:
        troca.setattr(licitacon, "LIMITE_ABERTO", 10)
        with pytest.raises(m23.MedicaoParada, match="grande demais"):
            ler(caminho)
    with zipfile.ZipFile(caminho, "a") as pacote:
        pacote.writestr("outro.csv", "")
    with pytest.raises(m23.MedicaoParada, match="um arquivo só"):
        ler(caminho)
    caminho.write_bytes(b"nada")
    with pytest.raises(m23.MedicaoParada, match="zip íntegro"):
        ler(caminho)


@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_zip_de_sp_em_outro_metodo_e_recusado_sem_abrir(tmp_path, monkeypatch, metodo, estragado):
    colunas = ["Código do Ajuste", "CNPJ da empresa contratada", "Nome da empresa contratada"]
    caminho = zip_de_sp(tmp_path, colunas, [["1", CPF, NOMES_SECRETOS["pf"]]])
    caminho.write_bytes(recomprimir(caminho.read_bytes(), metodo, estragado))
    conferir_recusa(monkeypatch, lambda: m23.descrever_ajustes(caminho, m23.Pessoas()), m23.MedicaoParada, "^sp.zip: não é um zip íntegro$",
                    [CPF, *PALAVRAS_SECRETAS])


@pytest.mark.parametrize("linha", ["x" * (licitacon.LIMITE_DA_LINHA + 1), '"\n";' * (licitacon.LIMITE_DA_LINHA // 2)], ids=["sem quebra", "entre aspas"])
def test_linha_gigante_do_zip_de_sp(tmp_path, linha):
    caminho = tmp_path / "sp.zip"
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as pacote:
        pacote.writestr("sp.csv", "Código do Ajuste;CNPJ da empresa contratada;Nome da empresa contratada\r\n" + linha)
    with pytest.raises(m23.MedicaoParada, match="^sp.zip, linha 2: passa de"):
        m23.descrever_ajustes(caminho, m23.Pessoas())


# ---------- TCE-RS ----------

def preco(numero, valor, descricao="ARROZ BRANCO", unidade="KG", data="2026-03-10") -> licitacon.PrecoHomologado:
    return licitacon.PrecoHomologado(licitacon.Chave(numero % 12, str(numero), 2026, "PCE"), 1, 1, descricao, unidade, 10.0, valor, data, "x")


def test_grupos_por_texto_igual_e_pelas_mesmas_palavras():
    precos = [preco(n, 10.0 + n % 2, "Arroz  branco" if n % 2 else "ARROZ BRANCO") for n in range(20)] + [preco(99, 5.0, "BRANCO ARROZ")]
    precos += [preco(200 + n, 10.0 ** (n % 5), "FEIJAO") for n in range(20)] + [preco(300, 1.0, unidade="PAC")]
    iguais = m23._por_grupo(precos, m23.normalizar_unidade)
    dados = m23.descrever_grupos(iguais)
    assert (dados["grupos"], dados["grupos_de_um_preco_so"], dados["com_20_precos_de_10_licitacoes"], dados["passam_na_regra"]) == (4, 2, 2, 1)
    assert (dados["precos_nos_que_passam"], dados["parcela_dos_precos"]) == (20, round(20 / 42, 4))
    palavras = m23._por_grupo(precos, lambda texto: tuple(sorted(set(classificar.normalizar(texto)))))
    assert m23.descrever_grupos(palavras)["precos_nos_que_passam"] == 21


def test_so_descricao_de_dez_licitacoes_ou_mais_vai_para_o_resultado():
    rara = NOMES_SECRETOS["pf"]
    precos = [preco(n, 10.0, "CENOURA") for n in range(servicos.MINIMO_DE_COMPRAS)] + [preco(1, 10.0, rara) for _ in range(50)]
    assert m23.mais_repetidas(m23._por_grupo(precos, m23.normalizar_unidade)) == [
        {"descricao": "CENOURA", "unidade": "KG", "precos": 10, "orgaos": 10, "mediana": 10.0, "passa_na_regra": False}]


def test_combustivel_contra_a_anp():
    resumos = {n: SimpleNamespace(mes=mes, uf=uf, produto=produto, mediana=mediana) for n, (mes, uf, produto, mediana) in enumerate([
        ("2026-03", "RS", "GASOLINA", 5.0), ("2026-03", "SP", "GASOLINA", 50.0), ("2026-03", "RS", "DIESEL S10", 6.0)])}
    precos = [preco(1, 5.5, "Gasolina Comum", "L"), preco(2, 7.0, "GASOLINA COMUM", "L"), preco(3, 5.0, "GASOLINA COMUM", "UN"),
              preco(4, 5.0, "GASOLINA COMUM", "L", data=None), preco(5, 5.0, "GASOLINA COMUM", "L", data="2026-04-01")]
    dados = m23.conferir_com_a_anp(precos, SimpleNamespace(resumos=resumos))
    assert (dados["GASOLINA COMUM"]["precos"], dados["GASOLINA COMUM"]["comparados"], dados["GASOLINA COMUM"]["a_ate_20_por_cento"]) == (4, 2, 0.5)
    assert dados["GASOLINA COMUM"]["razao"]["maximo"] == 1.4 and dados["OLEO DIESEL S10"]["razao"] is None


def catalogo_do_rs(url=m23.ARQUIVOS["tce_rs/licitacoes_2026.csv.zip"], licenca=None) -> dict:
    conjunto = {"name": m23.RS_CONJUNTO, "license_id": licenca, "metadata_modified": "2026-12-25T08:00:00",
                "resources": [{"url": url, "format": "ZIP"}]}
    return {"result": {"count": 9, "results": [conjunto, {**conjunto, "name": "licitacoes-pm-de-exemplo"}]}}


def test_catalogo_do_rs():
    dados = m23.descrever_catalogo(catalogo_do_rs())
    assert (dados["conjuntos_de_licitacoes"], dados["por_ano"], dados["licenca_no_catalogo"]) == (9, 1, {"conjuntos_lidos": 2, "com_licenca": 0})
    with pytest.raises(m23.MedicaoParada, match="outro arquivo"):
        m23.descrever_catalogo(catalogo_do_rs("https://exemplo.com/a.zip"))


def test_medicao_do_rs_nao_identifica_ninguem(tmp_path, monkeypatch):
    com_classe = classificar.Resultado(8915, 1.0, 1.0, None, "x")
    monkeypatch.setattr(m23.classificar, "carregar", lambda _: SimpleNamespace(classificar=lambda texto: com_classe))
    monkeypatch.setattr(m23.ref, "carregar_anp", lambda _: SimpleNamespace(resumos={}))
    pessoas_csv = (f"NR_DOCUMENTO,NM_PESSOA,LOGRADOURO,TELEFONE,DS_EMAIL\n{CPF},{NOMES_SECRETOS['pf']},,1,\n{CPF},,,,\n"
                   f"{DISTRIBUIDORA},DISTRIBUIDORA MODELO LTDA,Rua,1,a@b\n").encode("utf-8-sig")
    eventos = "CD_ORGAO,NR_LICITACAO,ANO_LICITACAO,CD_TIPO_MODALIDADE,TP_VEICULO_PUBLICACAO\n"
    eventos += "100,7,2026,PCE,P\n100,7,2026,PCE,P\n101,8,2026,PCE,U\n"
    itens = [item(1), item(2, vencedor=("F", CPF)), item(1, NR_LICITACAO="8", CD_ORGAO="101", DS_ITEM="SERVICO " + "A" * 200, CD_TIPO_FAMILIA="3")]
    da_camara = licitacao(NR_LICITACAO="8", TP_OBJETO="OUS", CD_ORGAO="101", NM_ORGAO="CM DE EXEMPLO")
    caminho = zipar(tmp_path, itens, [licitacao(), da_camara], pessoas=pessoas_csv, evento_lic=eventos.encode())
    pessoas = m23.Pessoas()
    dados = m23.medir_tce_rs(caminho, catalogo_do_rs(), pessoas)
    arquivo = dados["arquivo"]
    assert [arquivo[nome] for nome in ("licitacoes", "orgaos", "prefeituras", "licitacoes_de_prefeituras", "itens")] == [2, 2, 1, 1, 3]
    assert (arquivo["licitacoes_com_publicacao_no_pncp"], arquivo["parcela_no_pncp"], arquivo["itens_com_familia_do_leiaute"]) == (1, 0.5, 1)
    assert arquivo["itens_com_descricao_de_mais_de_200_letras"] == 1 and arquivo["itens_por_tipo_de_documento"] == {"J": 2, "F": 1}
    assert arquivo["cpf_com_dado_de_contato"] == {"NM_PESSOA": 1, "TELEFONE": 1}
    contagem = dados["leitura_do_modulo"]["contagem"]
    assert (contagem["itens"], contagem["aceitos"], contagem[licitacon.VENCEDOR_SEM_CNPJ], contagem[licitacon.OUTRO_OBJETO]) == (3, 1, 1, 1)
    assert dados["classe_inferida"]["parcela"] == 1.0 and limpo(dados)
    pessoas.conferir(json.dumps(dados, ensure_ascii=False))
    assert {CPF, DISTRIBUIDORA} <= pessoas.documentos


@pytest.mark.parametrize("nome", ["pessoas.csv", "evento_lic.csv"])
def test_tabela_extra_do_rs_tem_os_mesmos_limites(tmp_path, monkeypatch, nome):
    def ler(corpo: bytes | None) -> list[dict]:
        with licitacon.abrir(zipar(tmp_path, [item()], **{"evento_lic": b"A,B\n", nome.removesuffix(".csv"): corpo})) as pacote:
            return list(m23._tabela(pacote, nome))

    assert ler(b"\xef\xbb\xbfA,B\n1,2\n\n3,4\n") == [{"A": "1", "B": "2"}, {"A": "3", "B": "4"}]
    for linha in (b"x" * (licitacon.LIMITE_DA_LINHA + 1), b'"\n",' * (licitacon.LIMITE_DA_LINHA // 2)):
        with pytest.raises(licitacon.LicitaconInvalido, match=f"^{nome}, linha 2: passa de"):
            ler(b"A,B\n" + linha)
    with pytest.raises(m23.MedicaoParada, match=f"^{nome}: não é um CSV"):
        ler(b"A,B\n\xff\xfe")
    with pytest.raises(licitacon.LicitaconInvalido, match=f"não tem {nome}"):
        ler(None)
    # As tabelas do leitor passam do limite baixo antes; aqui só interessa a que ele não abre.
    with licitacon.abrir(zipar(tmp_path, [item()], **{nome.removesuffix(".csv"): b"A,B\n1,2\n"})) as pacote:
        monkeypatch.setattr(licitacon, "LIMITE_ABERTO", 3)
        with pytest.raises(licitacon.LicitaconInvalido, match=f"^{nome}: tem senha ou é grande demais"):
            list(m23._tabela(pacote, nome))
        monkeypatch.undo()
        pacote.getinfo(nome).flag_bits |= 1
        with pytest.raises(licitacon.LicitaconInvalido, match=f"^{nome}: tem senha ou é grande demais"):
            list(m23._tabela(pacote, nome))


@pytest.mark.parametrize("nome", ["pessoas.csv", "evento_lic.csv"])
@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_tabela_extra_do_rs_em_outro_metodo_e_recusada_sem_abrir(tmp_path, monkeypatch, nome, metodo, estragado):
    """As três tabelas do leitor estão certas: a recusa é a da tabela que só a medição lê."""
    caminho = zipar(tmp_path, [item()], evento_lic=f"A\n{CPF}\n".encode())
    caminho.write_bytes(recomprimir(caminho.read_bytes(), metodo, estragado, nome))
    with licitacon.abrir(caminho) as pacote:
        conferir_recusa(monkeypatch, lambda: list(m23._tabela(pacote, nome)), licitacon.LicitaconInvalido, f"^{nome}: não está num zip íntegro$",
                        [CPF, *PALAVRAS_SECRETAS])


# ---------- TCU ----------

WEBSERVICES = """<h2>Inabilitados</h2> <b>POST</b> https://certidoes.apps.tcu.gov.br/api/publico/responsaveis-inabilitados
<p>"tipoRegistro": "CPF"</p> POST https://certidoes.apps.tcu.gov.br/api/publico/responsaveis-inidoneos <!-- <b>GET</b>
https://certidoes.apps.tcu.gov.br/api/publico/responsaveis-inativos --> GET https://dados-abertos.apps.tcu.gov.br/api/x"""
TERMOS = """Os conteúdos possuem todos os direitos autorais e de propriedade intelectual reservados. 3. São proibidas reproduções ou outras formas de
 utilização para fins comerciais. 4. A republicação e divulgação de conteúdos públicos são permitidas, desde que citados fonte"""


def test_tcu_registra_o_metodo_documentado_e_o_que_ja_esta_no_ceis(tmp_path):
    ceis = arquivo_do_ceis(tmp_path, [
        sancao(1, **{"ÓRGÃO SANCIONADOR": "TRIBUNAL DE CONTAS DA UNIÃO", "CATEGORIA DA SANÇÃO": "Suspensão"}),
        sancao(2, **{"ÓRGÃO SANCIONADOR": "Tribunal de Contas da Uniao ", "CATEGORIA DA SANÇÃO": NOMES_SECRETOS["pf"], "TIPO DE PESSOA": ""}),
        sancao(3, **{"ÓRGÃO SANCIONADOR": "TRIBUNAL DE CONTAS DO ESTADO"})])
    dados = m23.descrever_tcu({"webservices": WEBSERVICES, "termos": TERMOS}, [{"key": "x"}], {"status": 405}, ceis)
    assert dados["metodo_documentado_por_lista"] == {"responsaveis-inabilitados": "POST", "responsaveis-inidoneos": "POST"}
    assert (dados["lista_de_inidoneos_por_get"], dados["listas_trazem_cpf"], dados["termos"]) == (
        405, True, {"direitos_reservados": True, "permite_republicar_citando_a_fonte": True, "proibe_uso_comercial": True})
    assert dados["ja_no_ceis"] == {"arquivo_de": "2026-12-24", "linhas": 2, "por_tipo_de_sancao_e_de_pessoa": {
        "Suspensão, tipo de pessoa J": 1, "fora da lista conhecida, tipo de pessoa vazio": 1}}
    assert limpo(dados) and not any(m23.descrever_tcu({"webservices": "", "termos": ""}, [], {}, ceis)["termos"].values())


# ---------- Querido Diário ----------

def test_querido_diario():
    respostas = {"cidades": {"cities": [{"state_code": "RS"}, {"state_code": "SP"}, {"state_code": "SP"}]},
                 "busca sem data": {"total_gazettes": 10_000},
                 "busca de dezembro": {"total_gazettes": 5, "gazettes": [{"url": "https://exemplo/a.PDF", "date": "2026-12-01"}]}}
    dados = m23.descrever_querido_diario(respostas, "<p>under the Creative Commons Attribution 4.0 International</p>", {"cidades": 1.0})
    assert (dados["cidades"], dados["cidades_por_uf"], dados["formato_do_original"]) == (3, {"SP": 2, "RS": 1}, {"pdf": 1})
    assert dados["licenca_do_conteudo"] == "CC-BY 4.0" and dados["parcela_dos_municipios"] == round(3 / 5570, 4)
    assert m23.descrever_querido_diario(respostas, "", {})["licenca_do_conteudo"] == "não achada"


# ---------- passos ----------

def rede_falsa(pasta: Path, chamadas: list) -> Coletor:
    def transporte(url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        assert metodo == "GET" and corpo is None and url.startswith("https://")
        chamadas.append(url)
        return (405, {}, b"") if url == m23.TCU_INIDONEOS else (200, {}, b"{}")

    def fluxo(url, *_):
        chamadas.append(url)
        return 200, {"Content-Length": "4"}, iter([b"zip!"]), lambda: None
    return Coletor(carregar_catalogo(), pasta / "cache", transporte, lambda _: None, lambda: 0.0, fluxo)


def test_baixar_so_usa_get_e_nao_repete_pedido(tmp_path):
    chamadas, pasta = [], tmp_path / "tribunais"
    coletor = rede_falsa(tmp_path, chamadas)
    m23.baixar(pasta, coletor)
    unicos = 2 + len(m23.SP_DESPESAS) + 1 + 2 + 1 + 1 + 3 + 1 + len(m23.ARQUIVOS)
    assert len(chamadas) == len(set(chamadas)) == unicos and set(ler_manifesto(pasta)) == set(m23.ARQUIVOS)
    m23.baixar(pasta, coletor)
    assert len(chamadas) == unicos  # nem a recusa do TCU é pedida de novo
    assert not any("compras.gov.br" in url or "receita" in url for url in chamadas)
    dados = m23.pedidos_desta_medicao(coletor, set(chamadas))
    assert (dados["total"], dados["de_exploracao"]) == (unicos, 0) and dados["por_dominio_e_status"]["certidoes.apps.tcu.gov.br"] == {"405": 1}
    coletor.obter(m23.TCU_DADOS_ABERTOS + "outra-pagina")
    coletor.obter("https://portal.tcu.gov.br/de-outra-medicao")
    dados = m23.pedidos_desta_medicao(coletor, set(chamadas[:unicos]))
    assert (dados["total"], dados["de_exploracao"]) == (unicos + 1, 1)
    with pytest.raises(m23.MedicaoParada, match="1 pedidos"):
        m23.pedidos_desta_medicao(coletor, {*chamadas, "https://exemplo.gov.br/"})


def test_medir_sem_os_arquivos_para_antes_de_ler_o_cache(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(m23, "_das_paginas", lambda m: pytest.fail("leu o cache"))
    assert m23.main(["medir", "--pasta", str(tmp_path)]) == 1 and "rode o passo baixar" in capsys.readouterr().err


def test_catalogo_de_fontes_cobre_a_medicao():
    enderecos = [*m23.SP_PAGINAS.values(), *m23.ARQUIVOS.values(), m23.RS_BUSCA, *m23.TCU_PAGINAS.values(), m23.TCU_INIDONEOS, m23.TCU_ACORDAOS,
                 *m23.QD_CONSULTAS.values(), m23.QD_DOCUMENTACAO, *m23.EXPLORACAO]
    assert {url.split("/")[2] for url in enderecos} <= set(carregar_catalogo()["fontes"]) and all(url.startswith("https://") for url in enderecos)


# ---------- o resultado versionado ----------

@pytest.fixture(scope="module")
def medido() -> dict:
    return json.loads(RESULTADO.read_text(encoding="utf-8"))


def test_o_leitor_e_o_que_a_medicao_achou(medido):
    do_rs = medido["tce_rs"]
    assert tuple(do_rs["arquivo"]["colunas_do_item"]) == licitacon.COLUNAS[licitacon.ITEM]
    assert set(licitacon.COLUNAS) <= set(do_rs["arquivo"]["tabelas"])
    contagem = copy.copy(do_rs["leitura_do_modulo"]["contagem"])
    assert contagem.pop("itens") == sum(contagem.values()) == do_rs["arquivo"]["itens"] and set(contagem) == {licitacon.ACEITOS, *licitacon.MOTIVOS}
    assert sum(do_rs["leitura_do_modulo"]["por_mes_da_homologacao"].values()) == contagem["aceitos"]
    assert max(do_rs["arquivo"]["tabelas"].values()) < licitacon.LIMITE_ABERTO
    assert all(linha["orgaos"] > 1 and linha["precos"] >= servicos.MINIMO_DE_COMPRAS for linha in do_rs["comparacao"]["descricoes_mais_repetidas"])


def test_o_orcamento_de_pedidos(medido):
    pedidos = medido["pedidos_de_rede"]["por_dominio_e_status"]
    fontes = carregar_catalogo()["fontes"]
    assert all(sum(status.values()) <= fontes[dominio]["teto"] for dominio, status in pedidos.items())
    assert sum(pedidos["transparencia.tce.sp.gov.br"].values()) <= 20
    assert not {"dadosabertos.compras.gov.br", "arquivos.receitafederal.gov.br"} & set(pedidos)
    assert medido["pedidos_de_rede"]["total"] == sum(sum(status.values()) for status in pedidos.values())


def test_o_resultado_nao_identifica_ninguem():
    texto = re.sub(r"[0-9a-f]{64}", "", RESULTADO.read_text(encoding="utf-8"))
    assert not s._CPF_NO_TEXTO.search(texto) and not re.search(r"[0-9]{14}|[0-9]{2}\.[0-9]{3}\.[0-9]{3}/", texto)
    assert not re.search(r"\b(?:LTDA|S/A|S\.A|EIRELI|EPP|MEI)\b", texto) and b"\r" not in RESULTADO.read_bytes()
