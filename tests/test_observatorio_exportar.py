"""Arquivos de dados, conciliação, varredura e trava de tamanho, com a carga fictícia. Sem rede."""
import csv
import hashlib
import io
import json
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from investigacao.m09_prova_de_conceito import DOMINIO_DA_COMPRA
from observatorio import exportar, gerar, precos
from observatorio.fornecedores import CadastroDoMes, Guarda
from tests import ficticio
from tests.ficticio import registro


@pytest.fixture
def tratados():
    return exportar.tratar(ficticio.carga(), ficticio.cadastro())


@pytest.fixture
def gravado(tratados, tmp_path, tmp_path_factory):
    exportar.gravar_dados(tratados, tmp_path, tmp_path_factory.mktemp("fichas"))
    return tmp_path


def ler(caminho):
    return json.loads(caminho.read_text(encoding="utf-8"))


def planilha(texto: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(texto, newline=""), delimiter=";"))


# ---------- link ----------

def test_link_usa_o_dominio_oficial_e_guarda_o_zero_a_esquerda():
    link = exportar.link_seguro("07001405900422025")
    assert link.startswith(f"https://{DOMINIO_DA_COMPRA}/") and link.endswith("07001405900422025")


@pytest.mark.parametrize("compra", [
    None, "", 7001405900422025, "7001405900422025", "070014059004220250", "0700140590042202X", "07001405900422025\n",
    "٠٧٠٠١٤٠٥٩٠٠٤٢٢٠٢٥", "javascript:alert(1)", "https://exemplo.com", " 7001405900422025", '0700140590042202"'])
def test_link_recusa_identificador_que_nao_tem_17_algarismos(compra):
    assert exportar.link_seguro(compra) is None


# ---------- CSV ----------

@pytest.mark.parametrize("valor,texto", [
    (None, ""), (0.0, "0"), (12.0, "12"), (0.24, "0,24"), (1234567.891, "1234567,891"), (1e-05, "0,00001"),
    (1e16, "10000000000000000"), (0.1 + 0.2, "0,30000000000000004")])
def test_decimal_brasileiro_nao_perde_algarismo_nem_usa_expoente(valor, texto):
    assert exportar.decimal_brasileiro(valor) == texto


def test_csv_neutraliza_formula(tratados):
    linhas = {int(linha["registro"]): linha for linha in planilha(exportar.csv_do_material(tratados.linhas))}
    assert linhas[49]["marca"] == "'" + ficticio.FORMULA
    assert linhas[50]["marca"] == "'+55 PECA"
    assert linhas[51]["marca"] == "'@LOTE"
    assert linhas[52]["marca"] == "'-1+1"
    assert not [celula for linha in linhas.values() for celula in linha.values() if celula[:1] in tuple("=+-@\t\r")]


def test_csv_guarda_identificador_longo_como_texto(tratados):
    linha = next(linha for linha in planilha(exportar.csv_do_material(tratados.linhas)) if linha["registro"] == "1")
    assert linha["compra"] == "compra 07001405900422025"
    assert linha["documento_do_fornecedor"] == f"CNPJ {ficticio.DISTRIBUIDORA}"
    assert (linha["preco_unitario"], linha["quantidade"], linha["unidade"]) == ("11", "100", "CX 50 UN")
    assert linha["origem"] == exportar.link_seguro("07001405900422025")


def test_csv_diz_que_a_marca_foi_omitida_e_o_que_nao_foi_avaliado(tratados):
    linhas = {int(linha["registro"]): linha for linha in planilha(exportar.csv_do_material(tratados.linhas))}
    assert linhas[38]["marca"] == linhas[41]["marca"] == linhas[48]["marca"] == exportar.MARCA_OMITIDA
    assert linhas[57]["marca"] == ""
    assert linhas[55]["valor_atipico"] == linhas[55]["unidade_a_conferir"] == "não avaliado"
    assert (linhas[50]["valor_atipico"], linhas[50]["unidade_a_conferir"]) == ("sim", "sim")
    assert (linhas[52]["valor_atipico"], linhas[52]["unidade_a_conferir"]) == ("sim", "não")
    assert linhas[37]["fornecedor"] == linhas[37]["classe_do_fornecedor"] and linhas[37]["documento_do_fornecedor"] == ""


def test_csv_traz_as_compras_mais_recentes_ate_o_teto(tratados, monkeypatch):
    monkeypatch.setattr(exportar, "LINHAS_NO_CSV", 5)
    datas = [linha["data"] for linha in planilha(exportar.csv_do_material(tratados.linhas))]
    assert len(datas) == 5 and datas == sorted(datas, reverse=True) and datas[0] == "2026-06-15"


# ---------- Parquet ----------

def test_um_parquet_por_classe_e_ano_com_as_colunas_do_esquema(gravado, tratados):
    pasta = gravado / "dados" / "parquet"
    arquivos = sorted(caminho.relative_to(pasta).as_posix() for caminho in pasta.rglob("*.parquet"))
    assert arquivos == ["classe-7510/2026.parquet", "classe-7510/sem-data.parquet", "classe-8110/2025.parquet"]
    linhas = []
    for nome in arquivos:
        tabela = pq.ParquetFile(pasta / nome).read()
        assert tabela.schema.remove_metadata() == exportar.ESQUEMA and tuple(tabela.column_names) == precos.COLUNAS
        linhas += tabela.to_pylist()
    assert sorted(linha["registro"] for linha in linhas) == sorted(linha["registro"] for linha in tratados.linhas)
    primeira = next(linha for linha in linhas if linha["registro"] == 1)
    assert primeira["compra"] == "07001405900422025" and primeira["item"] == "0700140590042202500001"
    assert primeira["uasg"] == "070014" and primeira["fornecedor_documento"] == ficticio.DISTRIBUIDORA
    sem_data = pq.ParquetFile(pasta / "classe-7510" / "sem-data.parquet").read().to_pylist()
    assert [(linha["registro"], linha["data"]) for linha in sem_data] == [(57, None)]


# ---------- JSON por material ----------

def test_resumo_do_material_soma_os_registros_e_separa_o_que_fica_fora(gravado):
    material = ler(gravado / "dados" / "pdm" / "500.json")
    assert (material["registros"], material["registros_na_fonte"], material["coleta"]) == (58, 900, "2026-11-13")
    assert (material["periodo"], material["cadastro_do_cnpj"]) == (["2026-01-15", "2026-06-15"], "2026-11")
    grupo, = material["codigos"][0]["unidades"]
    assert grupo["unidade"] == "CX 50 UN" and grupo["registros"] == 58
    assert grupo["fora_das_estatisticas"] == {"critério não confirmado": 1, "maior desconto": 1, precos.SEM_PRECO: 2}
    assert grupo["resumo"]["precos"] == 54 and grupo["resumo"]["minimo"] == 0.24 and grupo["resumo"]["maximo"] == 9000.0
    assert (grupo["valores_atipicos"], grupo["unidades_a_conferir"]) == (3, 2)
    for parte, soma in (("por_uf", 54), ("por_mes", 53)):  # um preço não tem data
        assert sum(linha["precos"] for linha in grupo[parte]) == soma
    assert sum(sum(faixa) for faixa in grupo["distribuicao"]["faixas"]) == 54
    assert sum(faixa[1] for faixa in grupo["distribuicao"]["faixas"]) == 3
    fornece = grupo["quem_fornece"]
    assert fornece["precos"] == 54 and round(sum(f["parcela"] for f in fornece["com_nome"] + fornece["sem_nome"]), 2) == 1
    assert len(grupo["compras_recentes"]) == exportar.COMPRAS_RECENTES
    for compra in grupo["compras_recentes"]:
        assert compra["link"] == exportar.link_seguro(compra["compra"]) is not None


def test_poucos_precos_nao_tem_quartil_nem_marca(gravado):
    material = ler(gravado / "dados" / "pdm" / "600.json")
    codigo, = material["codigos"]
    assert codigo["registros_na_fonte"] == 3 and material["registros_na_fonte"] is None
    grupo, = codigo["unidades"]
    assert grupo["resumo"]["q1"] is None and grupo["faixa_da_regra"] is None and grupo["distribuicao"] is None
    assert grupo["valores_atipicos"] is None and grupo["unidades_a_conferir"] is None


def test_indice_da_busca_tem_nome_codigos_e_contagem(gravado):
    indice = ler(gravado / "dados" / "indice.json")
    assert [(m["pdm"], m["codigos"], m["registros"]) for m in indice["materiais"]] == [("500", [100], 58), ("600", [200], 3)]
    assert indice["registros"] == 61 and indice["coleta_fim"] == "2026-11-13T04:14:12Z"


# ---------- manifesto ----------

def test_manifesto_traz_todo_arquivo_com_tamanho_e_sha256(gravado, tratados):
    manifesto = ler(gravado / "dados" / "manifesto.json")
    no_disco = {caminho.relative_to(gravado).as_posix() for caminho in gravado.rglob("*") if caminho.is_file()}
    assert {arquivo["arquivo"] for arquivo in manifesto["arquivos"]} == no_disco - {"dados/manifesto.json"}
    for arquivo in manifesto["arquivos"]:
        conteudo = (gravado / arquivo["arquivo"]).read_bytes()
        assert (arquivo["bytes"], arquivo["sha256"]) == (len(conteudo), hashlib.sha256(conteudo).hexdigest())
    parquet = [arquivo for arquivo in manifesto["arquivos"] if arquivo["arquivo"].endswith(".parquet")]
    assert sum(arquivo["registros"] for arquivo in parquet) == manifesto["registros"] == 61
    assert {(arquivo["classe"], arquivo["ano"]) for arquivo in parquet} == {(7510, "2026"), (7510, "sem-data"), (8110, "2025")}
    # Na carga fictícia, EXEMPLO está na marca comum e no nome de cinco mascarados; a regra omite as cinco também.
    omitidas = {linha["registro"] for linha in tratados.linhas if linha["marca_omitida"]}
    assert omitidas == {35, 36, 37, 40, 45} | {38, 41, 48} and manifesto["marcas_omitidas"] == len(omitidas)


# ---------- conciliação ----------

def test_conciliacao_fecha_por_pdm_em_registros_e_em_valor(gravado):
    conciliacao = ler(gravado / "dados" / "conciliacao.json")
    assert conciliacao["fechou"] is True
    assert (conciliacao["linhas_lidas"], conciliacao["repetidas"], conciliacao["versoes_antigas"]) == (71, 10, 0)
    assert conciliacao["registros_de_entrada"] == conciliacao["registros_gravados"] == 61
    # Conta feita aqui de novo, a partir dos registros de origem.
    por_pdm = {linha["pdm"]: linha for linha in conciliacao["por_pdm"]}
    for pdm in ("500", "600"):
        origem = [r for r in ficticio.registros() if str(r["codigoPdm"]) == pdm]
        soma = sum(Decimal(str(r["precoUnitario"])) * Decimal(str(r["quantidade"])) for r in origem if r["precoUnitario"] is not None)
        linha = por_pdm[pdm]
        assert linha["registros_de_entrada"] == linha["registros_gravados"] == len(origem) and linha["fechou"] is True
        assert Decimal(linha["valor_de_entrada"]) == Decimal(linha["valor_gravado"]) == soma
        assert linha["sem_preco_ou_quantidade"] == sum(1 for r in origem if r["precoUnitario"] is None)
    assert Decimal(conciliacao["valor_gravado"]) == sum(Decimal(linha["valor_gravado"]) for linha in por_pdm.values())


@pytest.mark.parametrize("campo,valor", [("preco", 11.01), ("quantidade", 99.0), ("preco", None), ("registro", 2), ("pdm", "600")])
def test_conciliacao_nao_fecha_quando_o_tratamento_muda_um_registro(tratados, tmp_path, campo, valor):
    next(linha for linha in tratados.linhas if linha["registro"] == 1)[campo] = valor
    with pytest.raises(exportar.ConciliacaoAberta):
        exportar.gravar_dados(tratados, tmp_path, tmp_path / "fichas")
    assert ler(tmp_path / "dados" / "conciliacao.json")["fechou"] is False
    assert not (tmp_path / "dados" / "manifesto.json").exists()


def test_conciliacao_nao_fecha_quando_falta_ou_sobra_linha_no_parquet(tratados, tmp_path, monkeypatch):
    original = exportar.gravar_parquet
    for nome, muda in (("falta", lambda linhas: linhas[1:]), ("sobra", lambda linhas: linhas + linhas[:1])):
        monkeypatch.setattr(exportar, "gravar_parquet", lambda pasta, linhas: original(pasta, muda(linhas)))
        with pytest.raises(exportar.ConciliacaoAberta, match="1 PDM"):
            exportar.gravar_dados(tratados, tmp_path / nome, tmp_path / "fichas")


def test_soma_da_conciliacao_e_exata():
    # Em ponto flutuante, 0,1 três vezes não dá 0,3.
    registros = [registro(chave, precoUnitario=0.1, quantidade=1.0) for chave in (1, 2, 3)]
    assert exportar._somar(("500", r["precoUnitario"], r["quantidade"]) for r in registros)["500"]["valor"] == Decimal("0.3")


# ---------- varredura ----------

CPF_DA_FONTE = "***.456.789-**"  # a fonte já entrega assim
COM_LETRAS = ficticio.cnpj("12ABC3450001")
GUARDA = Guarda([ficticio.NOMES_SECRETOS["pf"]], [(ficticio.MEI, m16.CNPJ_NUMERICO), (ficticio.CPF, m16.CPF),
                                                  ("***456789**", m16.MASCARADO_NA_FONTE), (COM_LETRAS, m16.CNPJ_ALFANUMERICO)], [])
NOME = ficticio.NOMES_SECRETOS["pf"]
MEI_PONTUADO = f"{ficticio.MEI[:2]}.{ficticio.MEI[2:5]}.{ficticio.MEI[5:8]}/{ficticio.MEI[8:12]}-{ficticio.MEI[12:]}"
CPF_PONTUADO = f"{ficticio.CPF[:3]}.{ficticio.CPF[3:6]}.{ficticio.CPF[6:9]}-{ficticio.CPF[9:]}"


@pytest.mark.parametrize("arquivo,conteudo", [
    ("a.json", json.dumps({"a": [{"b": f"marca {NOME.lower()}"}]})),
    ("a.json", json.dumps({NOME: 1})),
    ("a.json", json.dumps({"a": int(ficticio.MEI)})),
    ("a.json", json.dumps({"sha256": ficticio.MEI})),               # a exceção do SHA-256 exige o formato dele
    ("a.json", json.dumps({"sha256": NOME})),
    ("a.json", json.dumps({"marca": "a" * 26 + ficticio.CPF + "b" * 27})),  # 64 caracteres, mas em outro campo
    ("a.json", json.dumps({"valor_gravado": ficticio.CPF})),        # a das somas exige a parte decimal
    ("a.json", json.dumps({"valor": CPF_PONTUADO})),
    ("a.json", json.dumps({"valor": f"{ficticio.CPF}."})),
    ("a.json", json.dumps({"marca": f"{ficticio.CPF}.50"})),        # e só vale nos campos de soma
    ("a.csv", f"a;b\r\n1;{MEI_PONTUADO}\r\n"),
    ("a.csv", f'a;b\r\n1;"{NOME}"\r\n'),
    ("a.csv", "marca;descricao;orgao\r\n0,12345678901;item;orgao\r\n"),
    ("a.csv", "marca;descricao;orgao\r\nitem;12345678901;orgao\r\n"),
    ("a.csv", "marca;descricao;orgao\r\nitem;desc;0,12345678901\r\n"),
    ("a.csv", "preco_unitario;quantidade;preco_corrigido_ipca\r\n12345678901;1;1,0\r\n"),
    ("a.csv", "preco_unitario;quantidade;preco_corrigido_ipca\r\n1,0;12345678901;1,0\r\n"),
    ("a.csv", "preco_unitario;quantidade;preco_corrigido_ipca\r\n1,0;1,0;12345678901\r\n"),
    ("a.csv", "preco_unitario;quantidade\r\n0,12345678901 extra;1\r\n"),
    ("a.csv", "preco_unitario;quantidade\r\n1,0;2,0;0,12345678901\r\n"),   # célula extra além do cabeçalho
    ("a.csv", "preco_unitario;12345678901\r\n1,0;2,0\r\n"),              # cabeçalho sempre varrido
    ("a.html", f"<p>{NOME}</p>"),
    ("a.html", "<p><b>Fulana</b> Secreta <i>de</i> Exemplo</p>"),
    ("a.html", "<p>Ful&#97;na Secreta de Exemplo</p>"),
    ("a.html", f'<p title="{CPF_PONTUADO}">x</p>'),
    ("a.html", f"<!-- {NOME} --><p>x</p>"),
    ("a.js", f"const a = '{ficticio.MEI}';"),
    ("a.svg", f"<svg><title>{NOME}</title></svg>"),
    ("a.css", f"/* {CPF_PONTUADO} */"),
    ("a.csv", "marca\r\n123 456 789 01\r\n"),
    ("a.csv", "marca\r\n***456789**\r\n"),
    ("a.json", json.dumps({"marca": CPF_DA_FONTE})),
    ("a.json", json.dumps({"marca": "12abc345"})),
    ("a.html", f"<p>CPF {CPF_DA_FONTE}</p>"),
    ("a.html", "<p>A raiz é 66.777.888.</p>"),
    ("a.json", json.dumps({"descricao": "CPF 123456789-09"})),
    ("a.json", json.dumps({"descricao": "CPF 123.456.789–09"}, ensure_ascii=False)),
    ("a.csv", "marca;descricao\r\nx;123.456.789/09\r\n"),
    ("a.html", "<p>CPF <b>123.456.789</b> - 09</p>"),
])
def test_varredura_para_no_vazamento_e_nao_o_repete_na_mensagem(tmp_path, arquivo, conteudo):
    (tmp_path / arquivo).write_text(conteudo, encoding="utf-8")
    with pytest.raises(exportar.DadoPessoalNaSaida) as erro:
        exportar.varrer(tmp_path, GUARDA)
    mensagem = str(erro.value)
    assert mensagem.startswith(arquivo) and "SECRETA" not in mensagem.upper()
    assert not any(texto in mensagem for texto in (ficticio.MEI, ficticio.CPF, MEI_PONTUADO, CPF_PONTUADO))


@pytest.mark.parametrize("coluna", [pa.array(["x", NOME]), pa.array(["x", ficticio.CPF]), pa.array([1, int(ficticio.MEI)])])
def test_varredura_le_o_parquet(tmp_path, coluna):
    pq.write_table(pa.table({"coluna": coluna}), tmp_path / "a.parquet")
    with pytest.raises(exportar.DadoPessoalNaSaida, match="a.parquet"):
        exportar.varrer(tmp_path, GUARDA)


def test_soma_acima_de_dez_bilhoes_nao_e_tomada_por_cpf(tmp_path):
    carga = exportar.Carga([[registro(1, precoUnitario=123.45, quantidade=1e8)]], "2026-11-13T00:00:00Z", "2026-11-13T00:00:00Z")
    tratados = exportar.tratar(carga, ficticio.cadastro())
    conciliacao = exportar.gravar_dados(tratados, tmp_path / "site", tmp_path / "fichas")
    assert len(conciliacao["valor_gravado"].split(".")[0]) == 11
    assert exportar.varrer(tmp_path / "site", tratados.fornecedores.guarda) == 10


def test_varredura_aceita_o_que_pode_sair(tmp_path):
    resumo = "a" * 26 + "12345678901" + "b" * 27
    (tmp_path / "manifesto.json").write_text(json.dumps({"sha256": resumo, "compra": "07001405900422025"}), encoding="utf-8")
    (tmp_path / "a.html").write_text(f"<p>CNPJ {ficticio.DISTRIBUIDORA}</p><p>Fulana</p><p>Secreta</p>", encoding="utf-8")
    (tmp_path / "a.csv").write_text(
        "preco_unitario;quantidade;preco_corrigido_ipca;marca\r\n"
        "0,00001234567;0,00048828125;0,00000000001;MARCA\r\n",
        encoding="utf-8-sig",
    )
    assert exportar.varrer(tmp_path, GUARDA) == 3


def test_varredura_nao_toma_valor_data_nem_cnpj_exibido_por_cpf(tmp_path):
    (tmp_path / "a.html").write_text(
        "<p>R$ 123.456.789,09 em 30/11/2026, CNPJ 33.444.555/0001-81</p><p>TENSAO 220/380/440 60 HZ</p>", encoding="utf-8")
    (tmp_path / "a.json").write_text(json.dumps({"valor": "123456789.12", "total": "123456789.12", "compra": "10000105000012026",
                                                 "documento": ficticio.DISTRIBUIDORA, "data": "2026-11-30"}), encoding="utf-8")
    (tmp_path / "a.csv").write_text("descricao;preco_unitario\r\nR$ 123.456.789,00;123456789,09\r\n", encoding="utf-8-sig")
    assert exportar.varrer(tmp_path, GUARDA) == 3


def test_varredura_le_a_letra_menor_da_celula_em_outra_linha(tmp_path):
    """`td small` é um bloco na página. Emendado ao CNPJ, o nome da empresa não era reconhecido, e o de um mascarado dentro dele parava a geração."""
    guarda = Guarda([NOME], [], [f"{NOME} COMERCIO LTDA"])
    (tmp_path / "a.html").write_text(
        f"<table><tr><th><a href='x.html'>{NOME} COMERCIO LTDA</a><small>CNPJ 33.444.555/0001-00</small></th></tr></table>", encoding="utf-8")
    assert exportar.varrer(tmp_path, guarda) == 1


@pytest.mark.parametrize("celula", [f"{NOME}<small>CNPJ 33.444.555/0001-00</small>", f"x<small>{NOME}</small>",
                                    "<b>Fulana</b> Secreta de Exemplo<small>x</small>", "x<small><b>Fulana</b> Secreta de Exemplo</small>"])
def test_varredura_acha_o_nome_antes_e_dentro_da_letra_menor(tmp_path, celula):
    (tmp_path / "a.html").write_text(f"<table><tr><td>{celula}</td></tr></table>", encoding="utf-8")
    with pytest.raises(exportar.DadoPessoalNaSaida, match="nome"):
        exportar.varrer(tmp_path, GUARDA)


@pytest.mark.parametrize("linhas", [
    "<tr><td>123<td>456<td>789<td>01", "<tr><th>123<th>456<th>789<th>01", "<tr><td>123<tr><td>456<tr><td>789<tr><td>01"])
def test_varredura_separa_celulas_e_linhas_sem_fechamento(tmp_path, linhas):
    """Emendados, os algarismos de células vizinhas formariam um CPF. Dentro de uma célula só, partidos por marcação, formam."""
    pagina = tmp_path / "a.html"
    pagina.write_text(f"<table><thead><tr><th>A</thead><tbody>{linhas}</tbody></table>", encoding="utf-8")
    assert exportar.varrer(tmp_path, GUARDA) == 1
    pagina.write_text("<table><tbody><tr><td>1<td>123<b>456</b>78901<td>2</tbody></table>", encoding="utf-8")
    with pytest.raises(exportar.DadoPessoalNaSaida, match="documento"):
        exportar.varrer(tmp_path, GUARDA)


@pytest.mark.parametrize("marcacao", ["<tr><th>123.456</thead>789-01", "<tr><td>123.456</tbody>789-01", "123.456<thead>789-01",
                                      "123.456<tbody>789-01"])
def test_fronteira_de_thead_e_tbody_fecha_o_trecho(marcacao):
    trechos = exportar._textos_do_html(marcacao)
    assert set(trechos) == {"123.456", "789-01"}


@pytest.mark.parametrize("marcacao,trechos", [
    ("<p>um</p><p>dois</p>", ["um", "dois"]),
    ("<p title='dica'>um <b>dois</b> tres</p>", ["dica", "um ", "dois", " tres", "um dois tres"]),
    ("solto", ["solto"]), ("um<b>dois</b>", ["um", "dois", "umdois"])])
def test_texto_inteiro_sai_uma_vez_e_o_partido_sai_em_pedacos_e_junto(marcacao, trechos):
    assert exportar._textos_do_html(marcacao) == trechos


@pytest.mark.parametrize("celulas", [
    f"<th>{NOME}<td>1", f"<th>x<td>{NOME}<td>1", f"<th>x<td>{NOME}", "<th>x<td><b>Fulana</b> Secreta de Exemplo<tr><th>y",
    f"<th>{NOME}<small>CNPJ 33.444.555/0001-00</small><td>1", f"<th>x<small>{NOME}</small><td>1"])
def test_varredura_acha_o_nome_mascarado_em_celula_sem_fechamento(tmp_path, celulas):
    (tmp_path / "a.html").write_text(f"<table><tbody><tr>{celulas}</tbody></table>", encoding="utf-8")
    with pytest.raises(exportar.DadoPessoalNaSaida, match="nome"):
        exportar.varrer(tmp_path, GUARDA)


@pytest.mark.parametrize("celulas", [
    f"<th>{NOME} COMERCIO LTDA<small>CNPJ 33.444.555/0001-00</small><td>MARCA<td>1", f"<th>x<td>{NOME} COMERCIO LTDA<td>MARCA",
    f"<th>{NOME} COMERCIO LTDA<tr><th>MARCA"])
def test_varredura_reconhece_a_razao_social_exibida_em_celula_sem_fechamento(tmp_path, celulas):
    """Emendada à célula seguinte, "LTDAMARCA" esconderia a razão social, e o nome dentro dela pararia a geração."""
    guarda = Guarda([NOME], [], [f"{NOME} COMERCIO LTDA"])
    (tmp_path / "a.html").write_text(f"<table><tbody><tr>{celulas}</tbody></table>", encoding="utf-8")
    assert exportar.varrer(tmp_path, guarda) == 1


def test_varredura_nao_para_em_numero_nem_em_palavra_comum(tmp_path):
    """Entre os mascarados há um CNPJ de raiz igual a uma palavra e outro de raiz igual ao número de um registro."""
    guarda = Guarda([], [(ficticio.cnpj("COMERCIO0001"), m16.CNPJ_ALFANUMERICO), (ficticio.MEI, m16.CNPJ_NUMERICO),
                         ("***********", m16.MASCARADO_NA_FONTE)], ["INDUSTRIA EXEMPLO SA"], raizes_exibidas=["22333444"])
    (tmp_path / "a.html").write_text(
        f"<p>Comercio de alimento</p><p>registro 66777888</p><p>{ficticio.INDUSTRIA}</p><p>CNPJ 22.333.444/0001-00.</p>"
        "<table><tr><td>123</td><td>456</td><td>789</td><td>01</td></tr></table>", encoding="utf-8")
    (tmp_path / "a.json").write_text(
        json.dumps({"compra": "07001405900422025", "registro": 66777888, "data": "2026-01-15", "preco": 66777.888}), encoding="utf-8")
    (tmp_path / "a.csv").write_text("marca;preco_unitario\r\nCOMERCIO;1234567,89\r\n***********;0,24\r\n", encoding="utf-8-sig")
    (tmp_path / "a.css").write_text("/***********/ p { margin: 0 }", encoding="utf-8")
    assert exportar.varrer(tmp_path, guarda) == 4


def test_geracao_omite_a_marca_que_traz_o_documento_de_um_mascarado(tmp_path):
    """A geração inteira termina, e nenhum arquivo traz o documento nem a raiz. A marca de quem aparece e a palavra comum ficam."""
    visivel, palavra = ficticio.cnpj("98XYZ7650001"), ficticio.cnpj("COMERCIO0001")
    pontuado = f"{COM_LETRAS[:2]}.{COM_LETRAS[2:5]}.{COM_LETRAS[5:8]}/{COM_LETRAS[8:12]}-{COM_LETRAS[12:]}"
    da_fonte = {"niFornecedor": CPF_DA_FONTE, "nomeFornecedor": "BELTRANO"}
    com_letras = {"niFornecedor": COM_LETRAS, "nomeFornecedor": "FULANO DE TAL"}
    so_numeros = {"niFornecedor": ficticio.SLU, "nomeFornecedor": ficticio.NOMES_SECRETOS["slu"]}
    omitidas = [(da_fonte, CPF_DA_FONTE), (da_fonte, "***456789**"), (com_letras, COM_LETRAS), (com_letras, pontuado), (com_letras, "12ABC345"),
                (com_letras, "12.ABC.345"), (so_numeros, "11222333"), (so_numeros, "11.222.333."), ({}, pontuado), ({}, "123 456 789 01")]
    mantidas = [({}, "COMERCIO"), ({}, "ALIMENTO"), ({"niFornecedor": visivel, "nomeFornecedor": "EMPRESA VISIVEL LTDA"}, visivel),
                ({"niFornecedor": palavra, "nomeFornecedor": "SICRANO DE TAL"}, "MARCA EXEMPLO")]
    registros = [registro(chave, marca=marca, **campos) for chave, (campos, marca) in enumerate(omitidas + mantidas, 1)]
    cadastro = CadastroDoMes(
        mes="2026-11", natureza={**ficticio.NATUREZA, "12ABC345": "2062", "98XYZ765": "2062", "COMERCIO": "2062"},
        socios={**ficticio.SOCIOS, "12ABC345": [1, "2"], "98XYZ765": [2, "2"], "COMERCIO": [1, "2"]},
        ler_razoes_sociais=lambda basicos: ficticio.razoes(
            {b: nome for b, nome in {**ficticio.RAZOES_SOCIAIS, "98XYZ765": "EMPRESA VISIVEL LTDA"}.items() if b in basicos}))
    site = tmp_path / "site"
    medidas = gerar.gerar(exportar.Carga([registros], "2026-11-13T04:06:22Z", "2026-11-13T04:14:12Z"), cadastro, site)
    assert medidas["marcas_omitidas"] == len(omitidas)

    linhas = {linha["registro"]: linha for arquivo in site.rglob("*.parquet") for linha in pq.ParquetFile(arquivo).read().to_pylist()}
    assert [linhas[chave]["marca"] for chave in sorted(linhas)] == [None] * len(omitidas) + [marca for _, marca in mantidas]
    assert {linhas[chave]["fornecedor_classe"] for chave in (1, 2)} == {p.PESSOA_FISICA}
    textos = [texto.upper() for arquivo in site.rglob("*") if arquivo.is_file() and arquivo.suffix != ".png" for texto in exportar.textos_do_arquivo(arquivo)]
    for segredo in (CPF_DA_FONTE, "***456789**", COM_LETRAS, "12ABC345", "12.ABC.345", ficticio.SLU, "11222333", "11.222.333", "123 456 789 01"):
        assert not any(segredo in texto for texto in textos), segredo
    assert any(visivel in texto for texto in textos) and "COMERCIO" in textos


# ---------- tamanho ----------

def test_trava_de_tamanho(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "a.html").write_bytes(b"x" * 600)
    (tmp_path / "sub" / "b.json").write_bytes(b"x" * 401)
    assert exportar.TETO_DO_SITE == 800_000_000
    assert exportar.conferir_tamanho(tmp_path) == 1001
    assert exportar.conferir_tamanho(tmp_path, 1001) == 1001
    with pytest.raises(exportar.SiteGrandeDemais, match="1001 bytes e o teto é 1000"):
        exportar.conferir_tamanho(tmp_path, 1000)
    assert exportar.tamanho_por_formato(tmp_path) == {"html": {"arquivos": 1, "bytes": 600}, "json": {"arquivos": 1, "bytes": 401}}
