"""Páginas das unidades compradoras e comparação com órgãos parecidos. Registros fictícios, sem rede."""
import json
import re
import socket
from pathlib import Path
from random import Random

import pytest

from investigacao import privacidade as p
from investigacao.estatistica import quantil
from investigacao.m09_prova_de_conceito import DOMINIO_DA_COMPRA
from observatorio import coletar, exportar, fornecedores, gerar, orgaos, precos, qualidade, site
from observatorio.retiradas import Retiradas
from tests import ficticio
from tests.ficticio import registro
from tests.test_observatorio_acervo import A, B, cadastro, carga, publicar, segredos_em
from tests.test_observatorio_nomes_nulos import enderecos_ao_digitar
from tests.test_observatorio_site import FIM_DA_CELULA, Leitor

ORGAO, COLETA = "100001", {A: "2026-11-13T04:14:12Z", B: "2026-11-13T04:14:12Z"}
DA_INDUSTRIA = {"niFornecedor": ficticio.INDUSTRIA, "nomeFornecedor": "INDUSTRIA EXEMPLO S/A"}


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def compras(uasg: str, primeira: int, valores, **campos) -> list[dict]:
    """Um registro por preço, todos do mesmo órgão. Sem outro campo: esfera federal, no Pará."""
    return [registro(primeira + i, codigoUasg=uasg, nomeUasg=f"UNIDADE {uasg}", precoUnitario=valor, **campos)
            for i, valor in enumerate(valores)]


def pares_de(quantos: int, valores=(10.0, 20.0), primeira: int = 1000, uasg: int = 200000, **campos) -> list[dict]:
    return [r for i in range(quantos) for r in compras(str(uasg + i), primeira + 50 * i, valores, **campos)]


def calcular(registros: list[dict]) -> tuple[dict, dict]:
    """O índice e os resumos, sem as colunas de fornecedor que a comparação não usa."""
    juncao = precos.juntar([registros])["registros"]
    linhas = precos.tratar(juncao)
    fornecedores.aplicar(linhas, juncao, cadastro())
    return orgaos.calcular(linhas, COLETA)


def comparacao(registros: list[dict], uasg: str = ORGAO, codigo: int = 100) -> dict:
    achada, = [c for c in calcular(registros)[1][uasg]["comparacoes"] if c["codigo"] == codigo]
    return achada


def do_orgao(rodada, uasg: str = ORGAO) -> dict:
    return ficticio.ficha(rodada.tratados, "orgao", uasg)


def html_do(rodada, uasg: str = ORGAO) -> str:
    return (rodada.site / "orgao" / f"{uasg}.html").read_text(encoding="utf-8")


def indice_de(rodada) -> dict:
    return json.loads((rodada.site / "dados" / "orgaos.json").read_text(encoding="utf-8"))


VINTE = [30.0] * 20  # o bastante para o órgão ter página


# ---------- quem tem página ----------

def test_so_tem_pagina_quem_tem_o_minimo_de_registros(tmp_path):
    registros = compras("100001", 1, VINTE) + compras("100002", 100, VINTE[:19])
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert {a.name for a in (rodada.site / "orgao").iterdir()} == {"100001.html"}
    indice = indice_de(rodada)
    assert (indice["unidades_compradoras"], [o["uasg"] for o in indice["orgaos"]], indice["minimo_de_registros"]) == (2, ["100001"], 20)
    lista = " ".join((rodada.site / "orgaos.html").read_text(encoding="utf-8").split())
    assert "tem 2 unidades compradoras. 1 tem página, porque soma 20 registros ou mais" in lista and "UNIDADE 100002" not in lista


def test_sem_nenhum_orgao_com_registros_suficientes_o_indice_diz(tmp_path):
    rodada = publicar(tmp_path, carga([registro(1)], A), cadastro())
    assert list((rodada.site / "orgao").iterdir()) == []
    assert "Nenhuma unidade tem página nesta carga" in (rodada.site / "orgaos.html").read_text(encoding="utf-8")


@pytest.mark.parametrize("uasg", ["../../x", "..", "", " ", "12345", "1234567", "12345a", "ABCDEF", "123 56", " 123456", "123456 ", "123456\n",
                                  "123/56", "12.456", "-12345", "+12345", "１２３４５６", "١٢٣٤٥٦", None, 123456, True])
def test_codigo_que_nao_sao_seis_algarismos_nao_vira_arquivo(uasg):
    assert not orgaos.codigo_valido(uasg) and orgaos.codigo_valido("070014")


@pytest.mark.parametrize("uasg", ["../../fora", "12345", "ABCDEF"])
def test_orgao_com_codigo_invalido_nao_tem_pagina_e_isso_e_dito(tmp_path, uasg):
    rodada = publicar(tmp_path / "r", carga(compras(uasg, 1, VINTE) + compras(ORGAO, 100, VINTE), A), cadastro())
    assert {a.name for a in tmp_path.iterdir()} == {"r"} and {a.name for a in (rodada.site / "orgao").iterdir()} == {"100001.html"}
    assert indice_de(rodada)["com_registros_e_codigo_fora_do_formato"] == 1
    assert "1 outra tem registros suficientes, mas o código não está no formato da fonte" in " ".join(
        (rodada.site / "orgaos.html").read_text(encoding="utf-8").split())
    links = [a["href"] for a in Leitor((rodada.site / "qualidade.html").read_text(encoding="utf-8")).de("a") if "orgao/" in a["href"]]
    assert links == ["orgao/100001.html"]  # o outro aparece na lista de qualidade, sem link


def test_codigo_adulterado_no_indice_para_antes_de_virar_caminho(tmp_path):
    rodada = publicar(tmp_path, carga(compras(ORGAO, 1, VINTE), A), cadastro())
    caminho = rodada.site / "dados" / "orgaos.json"
    caminho.write_text(caminho.read_text(encoding="utf-8").replace('"uasg":"100001"', '"uasg":"../../dados/manifesto"'), encoding="utf-8")
    with pytest.raises(ValueError, match="código fora do formato"):
        site.gerar_site(rodada.site, tmp_path / "fichas")


def test_nome_e_lugar_sao_os_da_compra_mais_recente():
    registros = compras(ORGAO, 1, VINTE, dataCompra="2024-01-01", municipio="ANTIGO")
    registros[3].update(dataCompra="2026-05-01", nomeUasg="NOME NOVO", municipio="NOVO")
    registros[4].update(dataCompra="2026-06-01", nomeUasg=None, municipio=None)
    resumo = calcular(registros)[1][ORGAO]
    assert (resumo["nome"], resumo["municipio"], resumo["esfera"], resumo["uf"]) == ("NOME NOVO", "NOVO", "F", "PA")


# ---------- pares ----------

@pytest.mark.parametrize("quantos", [5, 6, 7, 11, 23])
def test_indice_equivale_a_retirar_cada_orgao_antes_de_ordenar(quantos):
    sorteio = Random(2712)
    ofertas = [(sorteio.choice([1., 2., 2., 3., 9.]), str(i), sorteio.choice([None, "2026-03-01", "2026-04-01"]))
               for i in range(quantos) for _ in range(1 + i % 4)]
    chave = (100, "UN", "F")
    indice = {chave: orgaos._Grupo(ofertas.copy())}
    for i in range(quantos):
        outros = [(valor, data) for valor, orgao, data in ofertas if orgao != str(i)]
        valores = sorted(valor for valor, _ in outros)
        datas = [data for _, data in outros if data]
        pares = orgaos._pares(indice, chave, str(i), None)
        assert (pares["orgaos"], pares["precos"]) == (quantos - 1, len(valores))
        if quantos - 1 < 5 or len(valores) < 10:
            assert pares["grupo"] == orgaos.SEM_PARES
        else:
            assert pares["grupo"] == orgaos.NO_BRASIL
            assert pares["periodo"] == [min(datas), max(datas)]
            assert [pares[k] for k in ("q1", "mediana", "q3")] == [quantil(valores, p) for p in (0.25, 0.5, 0.75)]


@pytest.mark.parametrize("data", [None, "2026-04-10"])
def test_periodo_exclui_as_duas_pontas_do_proprio_orgao(data):
    registros = compras(ORGAO, 1, VINTE, dataCompra="2026-01-01") + pares_de(5, dataCompra=data)
    registros[1]["dataCompra"] = "2026-05-01"
    assert comparacao(registros)["pares"]["periodo"] == ([data, data] if data else None)


def test_cobertura_do_material_usa_todos_os_precos_e_so_os_comparaveis(tmp_path):
    registros = compras(ORGAO, 1, VINTE, dataCompra="2026-04-02") + compras("200001", 50, [10.], dataCompra="2026-01-01")
    registros += compras("300001", 51, [1000.], criterioJulgamento="D", dataCompra="2025-06-01")
    registros.append(registro(52, codigoUasg=None, dataCompra=None))
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    grupo = json.loads((rodada.site / "dados/pdm/500.json").read_text(encoding="utf-8"))["codigos"][0]["unidades"][0]
    assert grupo["cobertura"] == {"unidades": 2, "periodo": ["2026-01-01", "2026-04-02"], "sem_data": 1, "sem_uasg": 1}
    conteudo = (rodada.site / "material/500.html").read_text(encoding="utf-8")
    assert "2 unidades compradoras identificadas · 01/01/2026 a 02/04/2026" in conteudo
    assert "1 preço sem código válido de unidade compradora · 1 preço sem data" in conteudo
    for pagina in (conteudo, html_do(rodada)):
        links = [a for a in Leitor(pagina).de("a") if DOMINIO_DA_COMPRA in a.get("href", "")]
        assert links and all("abrir compra no Compras.gov.br" in a["aria-label"] for a in links)


def test_datas_dos_dois_lados_e_compatibilidade_da_unidade(tmp_path):
    registros = compras(ORGAO, 1, VINTE, dataCompra="2026-05-02") + pares_de(5, dataCompra="2026-02-01")
    registros[-1]["dataCompra"] = "2026-03-02"
    pagina = html_do(publicar(tmp_path, carga(registros, A), cadastro()))
    assert "20 preços, 02/05/2026</small>" in pagina
    assert "5 órgãos, 10 preços, 01/02/2026 a 02/03/2026" in pagina
    assert "mesmo código de material e da mesma unidade" in pagina and "não explica a causa" in pagina


def test_sem_esfera_nao_significa_que_ninguem_mais_comprou(tmp_path):
    sem = compras(ORGAO, 1, VINTE, esfera=None, dataCompra=None)
    pagina = html_do(publicar(tmp_path, carga(sem + pares_de(5), A), cadastro()))
    assert "esfera do órgão não informada" in pagina and "nenhum outro órgão da esfera" not in pagina
    assert "20 preços, sem data informada" in pagina


@pytest.mark.parametrize("n,valores,minimo", [
    (4, (10., 10., 10.), "5 órgãos"), (5, (10.,), "10 preços"), (4, (10.,), "5 órgãos e 10 preços")])
def test_informa_so_o_minimo_que_falta(n, valores, minimo):
    dados = comparacao(compras(ORGAO, 1, VINTE) + pares_de(n, valores))
    assert site._linha_da_comparacao(dados, "F")[-1].endswith(f"<small>exige ao menos {minimo}</small>")


def test_motivos_na_linha_do_material_sem_preco():
    registros = compras(ORGAO, 1, VINTE[:10], criterioJulgamento="D") + compras(ORGAO, 11, VINTE[:10], capacidadeUnidadeFornecimento=0)
    for c in calcular(registros)[1][ORGAO]["comparacoes"]:
        assert site._linha_da_comparacao(c, "F")[-1] in {
            "<small>10 registros sem preço unitário confirmado</small>", "<small>10 registros com dúvida na unidade</small>"}


def test_pares_da_mesma_esfera_e_uf_com_as_contas_feitas_a_mao():
    registros = compras(ORGAO, 1, VINTE) + pares_de(5) + pares_de(5, (900.0,), 2000, 300000, estado="SP") \
        + pares_de(5, (900.0,), 3000, 400000, esfera="M")
    feito = comparacao(registros)
    # Cinco órgãos com 10 e 20: a mediana dos dez preços é 15. São Paulo e os municípios não entram.
    assert feito["pares"] == {"grupo": "mesma esfera e UF", "orgaos": 5, "precos": 10, "mediana": 15.0, "q1": 10.0, "q3": 20.0,
                              "periodo": ["2026-01-15", "2026-06-15"]}
    assert (feito["precos"], feito["mediana"], feito["razao"]) == (20, 30.0, 2.0)


@pytest.mark.parametrize("valores", [[30.0] * 20, [0.01] * 20, [99999.0] * 20, [30.0] * 300])
def test_o_proprio_orgao_nunca_mexe_na_distribuicao_dos_pares(valores):
    """Com 300 preços dele no grupo, a mediana dos pares continua a dos outros."""
    pares = comparacao(compras(ORGAO, 1, valores) + pares_de(5, primeira=5000))["pares"]
    assert (pares["orgaos"], pares["precos"], pares["mediana"]) == (5, 10, 15.0)


@pytest.mark.parametrize("na_uf,valores,grupo,quantos", [
    (5, (10.0, 20.0), orgaos.MESMA_UF, 5),    # o mínimo exato: 5 órgãos e 10 preços
    (4, (10.0, 20.0, 30.0), orgaos.NO_BRASIL, 9),  # órgãos de menos
    (5, (10.0,), orgaos.NO_BRASIL, 10),       # preços de menos
    (0, (), orgaos.NO_BRASIL, 5)])
def test_sem_o_minimo_na_uf_valem_os_da_mesma_esfera_no_brasil(tmp_path, na_uf, valores, grupo, quantos):
    registros = compras(ORGAO, 1, VINTE) + pares_de(na_uf, valores) + pares_de(5, primeira=3000, uasg=300000, estado="SP")
    pares = comparacao(registros)["pares"]
    assert (pares["grupo"], pares["orgaos"]) == (grupo, quantos)  # no Brasil, os da UF também contam
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert do_orgao(rodada)["comparacoes"][0]["pares"]["grupo"] == grupo and f"{grupo}<small>" in html_do(rodada)


def test_exterior_nao_completa_o_minimo_de_cinco_orgaos_no_brasil(tmp_path):
    registros = compras(ORGAO, 1, VINTE) + pares_de(4, (10., 10., 10.))
    registros += pares_de(1, (10., 10., 10.), 3000, 300000, estado="EX", municipio=None, codigoMunicipio=None)
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    feito = do_orgao(rodada)["comparacoes"][0]
    assert (feito["pares"]["orgaos"], feito["pares"]["precos"], feito["razao"]) == (4, 12, None)
    assert "sem pares suficientes<small>4 órgãos, 12 preços</small>" in html_do(rodada)
    assert "órgãos no exterior (EX)" in (rodada.site / "metodologia.html").read_text(encoding="utf-8")


def test_exterior_nao_e_uma_uf_e_o_orgao_conserva_suas_compras():
    exterior = pares_de(6, VINTE, estado="EX", municipio=None, codigoMunicipio=None)
    feito = comparacao(exterior, "200000")
    assert (feito["registros"], feito["mediana"], feito["pares"]["grupo"]) == (20, 30., orgaos.SEM_PARES)
    nacionais = pares_de(5, (10., 10.), 3000, 300000)
    feito = comparacao(exterior + nacionais, "200000")
    assert (feito["pares"]["grupo"], feito["pares"]["orgaos"], feito["razao"]) == (orgaos.NO_BRASIL, 5, 3.)


def test_sem_pares_suficientes_nao_ha_mediana_nem_razao(tmp_path):
    registros = compras(ORGAO, 1, VINTE) + pares_de(4) + pares_de(30, primeira=3000, uasg=300000, esfera="M")
    feito = comparacao(registros)
    assert feito["pares"] == {"grupo": "sem pares suficientes", "orgaos": 4, "precos": 8, "mediana": None, "q1": None, "q3": None, "periodo": None}
    assert feito["razao"] is None and feito["mediana"] == 30.0
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert "sem pares suficientes<small>4 órgãos, 8 preços</small>" in html_do(rodada)
    assert indice_de(rodada)["comparacoes"] == {"mesma esfera e UF": 0, "mesma esfera no Brasil": 0, "sem pares suficientes": 1}


def test_orgao_sozinho_no_codigo_diz_que_nao_ha_outro(tmp_path):
    rodada = publicar(tmp_path, carga(compras(ORGAO, 1, VINTE), A), cadastro())
    assert "sem pares suficientes<small>nenhum outro órgão da esfera</small>" in html_do(rodada)


def test_o_que_nao_foi_informado_nao_e_igual_a_outro_que_nao_foi():
    sem_esfera = compras(ORGAO, 1, VINTE, esfera=None) + pares_de(6, esfera=None)
    assert comparacao(sem_esfera)["pares"] == {"grupo": orgaos.SEM_PARES, "orgaos": 0, "precos": 0, "mediana": None, "q1": None, "q3": None,
                                               "periodo": None}
    sem_uf = compras(ORGAO, 1, VINTE, estado=None) + pares_de(6, estado=None)
    assert comparacao(sem_uf)["pares"]["grupo"] == orgaos.NO_BRASIL


def test_so_o_mesmo_codigo_na_mesma_unidade_entra_nos_pares():
    outra_unidade = {"capacidadeUnidadeFornecimento": 100.0}
    registros = compras(ORGAO, 1, VINTE) + pares_de(6, (1.0, 2.0), **outra_unidade) + pares_de(
        6, (1.0, 2.0), 3000, 300000, codigoItemCatalogo=101)
    assert comparacao(registros)["pares"]["orgaos"] == 0


# ---------- quais preços entram ----------

def test_so_entra_preco_unitario_com_unidade_sem_duvida():
    """Um registro de cada caso no órgão. Só os 20 comuns entram na mediana dele."""
    embalagem = {"siglaUnidadeFornecimento": "EMB", "siglaUnidadeMedida": "KG"}
    casos = [{"criterioJulgamento": "D"}, {"criterioJulgamento": "0"}, {"precoUnitario": None}, {"precoUnitario": 0.0}]
    registros = compras(ORGAO, 1, VINTE) + [registro(50 + i, codigoUasg=ORGAO, **{"precoUnitario": 5000.0, **caso}) for i, caso in enumerate(casos)]
    registros.append(registro(60, codigoUasg=ORGAO, precoUnitario=5000.0, quantidade=1.0))  # lote com quantidade 1: a conferir
    feito = comparacao(registros + pares_de(5))
    assert (feito["registros"], feito["precos"], feito["mediana"], feito["valores_atipicos"]) == (25, 20, 30.0, 0)
    assert feito["fora_da_comparacao"] == {"sem_preco_unitario": 4, "unidade_em_duvida": 1}
    # Em outro código, a embalagem sem capacidade e o registro sem unidade também ficam fora. Com a capacidade, entra.
    for campos, entra in (({**embalagem, "capacidadeUnidadeFornecimento": 0.0}, 0), ({**embalagem, "capacidadeUnidadeFornecimento": 5.0}, 1),
                          ({"siglaUnidadeFornecimento": None, "siglaUnidadeMedida": None, "capacidadeUnidadeFornecimento": 0.0}, 0),
                          ({"siglaUnidadeFornecimento": "KG", "siglaUnidadeMedida": None, "capacidadeUnidadeFornecimento": 0.0}, 1)):
        outro = comparacao([*registros, registro(70, codigoUasg=ORGAO, codigoItemCatalogo=101, **campos)], codigo=101)
        assert (outro["precos"], outro["fora_da_comparacao"]["unidade_em_duvida"]) == (entra, 1 - entra), campos


def test_unidade_a_conferir_e_maior_desconto_tambem_ficam_fora_dos_pares():
    limpos = compras(ORGAO, 1, VINTE) + pares_de(5)
    sujos = [registro(7000 + i, codigoUasg="200000", precoUnitario=9000.0, quantidade=1.0) for i in range(3)] + [
        registro(7100 + i, codigoUasg="200001", precoUnitario=9000.0, criterioJulgamento="D") for i in range(3)]
    juncao = precos.juntar([limpos + sujos])["registros"]
    assert sum(linha["unidade_a_conferir"] is True for linha in precos.tratar(juncao)) == 3
    assert comparacao(limpos + sujos)["pares"] == comparacao(limpos)["pares"]


def test_orgao_sem_preco_comparavel_aparece_sem_comparacao(tmp_path):
    registros = compras(ORGAO, 1, VINTE, criterioJulgamento="D") + pares_de(5)
    feito = comparacao(registros)
    assert (feito["precos"], feito["mediana"], feito["periodo"], feito["pares"], feito["razao"]) == (0, None, None, None, None)
    pagina = html_do(publicar(tmp_path, carga(registros, A), cadastro()))
    assert "sem preço comparável" in pagina and "Fora da comparação: 20 registros sem preço unitário confirmado" in pagina


def test_valor_atipico_continua_na_conta_e_a_pagina_avisa(tmp_path):
    """Preço alto com quantidade comum: é valor atípico, mas não há dúvida na unidade."""
    registros = compras(ORGAO, 1, [300.0], quantidade=50.0) + compras(ORGAO, 100, VINTE, codigoItemCatalogo=101) + pares_de(12)
    feito = comparacao(registros)
    assert (feito["precos"], feito["mediana"], feito["valores_atipicos"], feito["razao"]) == (1, 300.0, 1, 20.0)
    assert feito["aviso"] == "confira a unidade"
    pagina = html_do(publicar(tmp_path, carga(registros, A), cadastro()))
    assert '<a class="selo atipico" href="../metodologia.html#valor-atipico">1 valor atípico</a>' in pagina
    assert re.search(r'>20,00<br><a class="selo" href="\.\./metodologia\.html#orgaos">confira a unidade</a>' + FIM_DA_CELULA, pagina)


@pytest.mark.parametrize("do_orgao_,razao,aviso", [
    (149.0, 9.9333, None), (150.0, 10.0, "confira a unidade"), (1.51, 0.1007, None), (1.5, 0.1, "confira a unidade")])
def test_diferenca_de_dez_vezes_leva_aviso_para_cima_e_para_baixo(do_orgao_, razao, aviso):
    feito = comparacao(compras(ORGAO, 1, [do_orgao_] * 20, quantidade=50.0) + pares_de(5))
    assert (feito["razao"], feito["aviso"]) == (razao, aviso)


@pytest.mark.parametrize("do_orgao_,dos_pares,razao", [(1.4, 0.14, 10.0), (2.3, 0.23, 10.0), (0.14, 1.4, 0.1), (0.03, 0.3, 0.1)])
def test_dez_vezes_exatas_levam_aviso_mesmo_com_a_conta_em_binario(do_orgao_, dos_pares, razao):
    """1,40 dividido por 0,14 dá 9,999999999999998 no computador, e a página mostra 10,00."""
    feito = comparacao(compras(ORGAO, 1, [do_orgao_] * 20, quantidade=50.0) + pares_de(5, (dos_pares, dos_pares)))
    assert (feito["razao"], feito["aviso"]) == (razao, "confira a unidade")


def test_preco_quase_zero_dos_pares_nao_para_a_geracao(tmp_path):
    """A mediana sai com o preço, e não com o zero que seis casas dariam, e a conta usa a que não foi arredondada."""
    registros = compras(ORGAO, 1, [1.0] * 20) + pares_de(5, (1e-7, 1e-7))
    feito = comparacao(registros)
    assert (feito["pares"]["mediana"], feito["razao"], feito["aviso"]) == (1e-7, 1e7, "confira a unidade")
    assert publicar(tmp_path, carga(registros, A), cadastro()).medidas["conciliacao"]["fechou"] is True


def test_razao_que_nao_cabe_num_numero_nao_e_calculada(tmp_path):
    """1e300 dividido por 1e-20 passa do maior número de ponto flutuante, e o JSON não tem infinito. O aviso para conferir continua."""
    registros = compras(ORGAO, 1, [1e300] * 20) + pares_de(5, (1e-20, 1e-20))
    feito = comparacao(registros)
    assert (feito["mediana"], feito["pares"]["mediana"]) == (1e300, 1e-20)
    assert (feito["razao"], feito["aviso"]) == (None, "confira a unidade")
    json.dumps(feito, allow_nan=False)
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert do_orgao(rodada)["comparacoes"][0]["razao"] is None and indice_de(rodada)["avisos"]["confira a unidade"] == 1
    pagina = html_do(rodada)
    assert "não calculada<br>" in pagina and ">confira a unidade</a>" in pagina


@pytest.mark.parametrize("alto,razao,aviso", [(50.0, 1.0, None), (50.1, None, "faixa dos pares larga demais")])
def test_pares_que_nao_informam_a_mesma_coisa_nao_dao_razao(tmp_path, alto, razao, aviso):
    """Metade deles lança a peça a 10 e metade a caixa a 50: a mediana cai entre as duas e não é o preço de nenhuma."""
    registros = compras(ORGAO, 1, [30.0] * 20) + pares_de(6, (10.0, alto))
    feito = comparacao(registros)
    assert (feito["pares"]["q1"], feito["pares"]["q3"], feito["razao"], feito["aviso"]) == (10.0, alto, razao, aviso)
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    pagina = html_do(rodada)
    assert ("não calculada<br>" in pagina) is (razao is None) and f"R$ 10,00 a R$ {alto:.2f}".replace(".", ",") in pagina
    assert "1 de 1 combinação de código e unidade tem pares" in " ".join(pagina.split())
    assert indice_de(rodada)["avisos"] == {"faixa dos pares larga demais": int(razao is None), "confira a unidade": 0}


def test_razao_muito_pequena_nao_vira_zero(tmp_path):
    registros = compras(ORGAO, 1, [0.01] * 20) + pares_de(5, (100.0, 200.0))
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert do_orgao(rodada)["comparacoes"][0]["razao"] == 0.0001 and "menos de 0,01" in html_do(rodada)


# ---------- ordem e enquadramento ----------

def test_listas_seguem_o_alfabeto_e_nunca_o_preco(tmp_path):
    outro = {"codigoPdm": 501, "nomePdm": "ÁGUA", "codigoItemCatalogo": 102}
    # Pelo preço, a ordem seria Água, ZELO e MEIO, ou o contrário; pelo código, também não é a do alfabeto.
    registros = [*compras("100009", 1, [1.0] * 20), *compras("100001", 100, [50.0] * 20), *compras("100005", 200, [900.0] * 20),
                 *compras("100005", 300, [950.0], **outro)]
    for r in registros:
        r["nomeUasg"] = {"100009": "Água Limpa", "100001": "ZELO", "100005": "MEIO"}[r["codigoUasg"]]
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert [o["nome"] for o in indice_de(rodada)["orgaos"]] == ["Água Limpa", "MEIO", "ZELO"]
    lista = (rodada.site / "orgaos.html").read_text(encoding="utf-8")
    assert re.findall(r'<th scope="row"><a href="(.*?)">(.*?)</a>', lista) == [
        ("orgao/100009.html", "Água Limpa"), ("orgao/100005.html", "MEIO"), ("orgao/100001.html", "ZELO")]
    assert [c["material"] for c in do_orgao(rodada, "100005")["comparacoes"]] == ["ÁGUA", "MATERIAL DE EXEMPLO"]


def test_enquadramento_abre_o_indice_e_a_pagina_e_esta_na_metodologia(tmp_path):
    rodada = publicar(tmp_path, carga(compras(ORGAO, 1, VINTE), A), cadastro())
    frase = orgaos.O_QUE_COMPARA
    assert "nunca avalia a conduta de quem comprou" in frase
    for fator in ("lote", "entrega", "distância", "prazo", "data da compra", "marca", "especificação"):
        assert fator in frase
    for pagina in (html_do(rodada), (rodada.site / "orgaos.html").read_text(encoding="utf-8")):
        assert frase in pagina[:pagina.index("<h2" if "<h2" in pagina else "<table")] and "que ainda é parcial" in pagina
    metodologia = (rodada.site / "metodologia.html").read_text(encoding="utf-8")
    secao = metodologia[metodologia.index('id="orgaos"'):metodologia.index('id="reportar"')]
    assert frase in secao and "5 órgãos e 10 preços" in " ".join(secao.split()) and "O próprio órgão fica fora dos pares" in secao


def test_pagina_traz_a_tabela_inteira_por_mais_longa_que_seja(tmp_path):
    """Não há outro arquivo com a lista completa: o que a página cortasse só se acharia refazendo a conta a partir do Parquet."""
    registros = [r for n in range(260) for r in compras(ORGAO, n + 1, [10.0], codigoItemCatalogo=1000 + n)]
    pagina = html_do(publicar(tmp_path, carga(registros, A), cadastro()))
    tabela = pagina[pagina.index("em ordem alfabética do material</caption>"):]
    codigos = re.findall(r"<small>(1[0-9]{3}), ", tabela[:tabela.index("</table>")])
    assert sorted(map(int, codigos)) == list(range(1000, 1260)) and "com mais registros" not in pagina


# ---------- fornecedores ----------

MISTOS = [*compras(ORGAO, 1, [10.0] * 10), *compras(ORGAO, 20, [10.0] * 4, **DA_INDUSTRIA),
          *compras(ORGAO, 30, [10.0] * 3, niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["pf"]),
          *compras(ORGAO, 40, [10.0] * 2, niFornecedor=ficticio.MEI, nomeFornecedor=f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}"),
          *compras(ORGAO, 50, [10.0], niFornecedor=ficticio.SLU, nomeFornecedor=ficticio.NOMES_SECRETOS["slu"])]
# O mesmo órgão na outra classe, em que as mesmas pessoas também vendem.
NA_OUTRA_CLASSE = [{**r, "idItemCompra": r["idItemCompra"] + 500, "codigoClasse": B, "nomeClasse": "OUTRA CLASSE", "codigoPdm": 600,
                    "nomePdm": "OUTRO MATERIAL", "codigoItemCatalogo": 200} for r in MISTOS]


def test_fornecedores_somam_os_registros_e_nao_dizem_quantos_estao_sem_nome(tmp_path):
    rodada = publicar(tmp_path, carga(MISTOS, A), cadastro())
    assert do_orgao(rodada)["fornecedores"] == {
        "com_nome": [{"documento": ficticio.DISTRIBUIDORA, "nome": "DISTRIBUIDORA MODELO LTDA", "registros": 10},
                     {"documento": ficticio.INDUSTRIA, "nome": "INDUSTRIA EXEMPLO S/A", "registros": 4}],
        "demais_com_nome": None,
        "sem_nome": [{"classe": p.PESSOA_FISICA, "registros": 3}, {"classe": p.MEI, "registros": 2}, {"classe": p.UMA_PESSOA, "registros": 1}]}
    pagina = html_do(rodada)
    assert "O de fornecedores diferentes não é informado" in pagina and f"{p.PESSOA_FISICA} (" not in pagina
    assert segredos_em(tmp_path) == []


def test_quem_passa_do_limite_da_lista_fica_somado(tmp_path, monkeypatch):
    monkeypatch.setattr(orgaos, "COM_NOME_NA_LISTA", 1)
    rodada = publicar(tmp_path, carga(MISTOS, A), cadastro())
    feito = do_orgao(rodada)["fornecedores"]
    assert len(feito["com_nome"]) == 1 and feito["demais_com_nome"] == {"fornecedores": 1, "registros": 4}
    assert "outras pessoas jurídicas (1)" in html_do(rodada)


def test_classe_mantida_da_a_mesma_pagina_de_uma_coleta_so(tmp_path):
    """Quem está sem nome na classe mantida não tem identificador: nenhuma contagem pode depender disso."""
    base = publicar(tmp_path / "1", carga(MISTOS + pares_de(5), A), cadastro())
    segunda = publicar(tmp_path / "2", carga(NA_OUTRA_CLASSE, B), cadastro(), base.anexos)
    direta = publicar(tmp_path / "d", carga(MISTOS + pares_de(5) + NA_OUTRA_CLASSE, A, B), cadastro())
    assert do_orgao(segunda) == do_orgao(direta) and do_orgao(segunda)["registros"] == 40
    assert html_do(segunda) == html_do(direta)
    assert indice_de(segunda)["orgaos"] == indice_de(direta)["orgaos"]
    assert {f["classe"]: f["registros"] for f in do_orgao(segunda)["fornecedores"]["sem_nome"]} == {
        p.PESSOA_FISICA: 6, p.MEI: 4, p.UMA_PESSOA: 2}
    assert segredos_em(tmp_path / "2") == [] and coletar.verificar_release(segunda.anexos)["registros"] == 50


def test_orgao_so_na_classe_mantida_continua_com_pagina(tmp_path):
    base = publicar(tmp_path / "1", carga(MISTOS, A), cadastro())
    outros = [{**r, "codigoUasg": "100002", "nomeUasg": "OUTRA"} for r in NA_OUTRA_CLASSE]
    segunda = publicar(tmp_path / "2", carga(outros, B), cadastro("2026-12"), base.anexos)
    assert {k: v for k, v in do_orgao(segunda).items() if k != "cadastro_do_cnpj"} == {
        k: v for k, v in do_orgao(base).items() if k != "cadastro_do_cnpj"}
    assert (do_orgao(base)["cadastro_do_cnpj"], do_orgao(segunda)["cadastro_do_cnpj"]) == ("2026-11", "2026-12")


def test_quem_perde_o_nome_no_cadastro_novo_some_da_pagina_do_orgao(tmp_path):
    base = publicar(tmp_path / "1", carga(MISTOS, A), cadastro())
    segunda = publicar(tmp_path / "2", carga([{**r, "codigoUasg": "100002"} for r in NA_OUTRA_CLASSE if r["niFornecedor"] == ficticio.INDUSTRIA], B),
                       cadastro("2026-12", _33444555=[1, "2"]), base.anexos)
    feito = do_orgao(segunda)["fornecedores"]
    assert [f["documento"] for f in feito["com_nome"]] == [ficticio.INDUSTRIA]
    assert {f["classe"]: f["registros"] for f in feito["sem_nome"]}[p.UMA_PESSOA] == 11
    assert segredos_em(tmp_path / "2", ("DISTRIBUIDORA", ficticio.DISTRIBUIDORA)) == []


@pytest.mark.parametrize("com_base", [False, True])
def test_retirada_por_cnpj_e_por_registro(tmp_path, com_base):
    pedidos = Retiradas(raizes=frozenset({ficticio.DISTRIBUIDORA[:8]}), registros=frozenset({20}), pedidos=2)
    if com_base:
        base = publicar(tmp_path / "1", carga(MISTOS, A), cadastro())
        rodada = publicar(tmp_path / "2", carga(NA_OUTRA_CLASSE, B), cadastro(), base.anexos, pedidos)
    else:
        rodada = publicar(tmp_path / "2", carga(MISTOS + NA_OUTRA_CLASSE, A, B), cadastro(), pedidos=pedidos)
    feito = do_orgao(rodada)
    assert feito["fornecedores"]["com_nome"] == [{"documento": ficticio.INDUSTRIA, "nome": "INDUSTRIA EXEMPLO S/A", "registros": 7}]
    assert {f["classe"]: f["registros"] for f in feito["fornecedores"]["sem_nome"]}[p.SEM_CONFIRMACAO] == 21
    assert sum(f["registros"] for parte in ("com_nome", "sem_nome") for f in feito["fornecedores"][parte]) == feito["registros"] == 40
    assert segredos_em(tmp_path / "2", (*ficticio.PALAVRAS_SECRETAS, "DISTRIBUIDORA", ficticio.DISTRIBUIDORA)) == []


def test_sem_o_cadastro_ninguem_tem_nome_e_os_precos_nao_mudam(tmp_path):
    sem = publicar(tmp_path / "s", carga(MISTOS + pares_de(5), A), fornecedores.SEM_CADASTRO)
    com = publicar(tmp_path / "c", carga(MISTOS + pares_de(5), A), cadastro())
    assert do_orgao(sem)["fornecedores"]["com_nome"] == [] and do_orgao(sem)["comparacoes"] == do_orgao(com)["comparacoes"]
    assert segredos_em(tmp_path / "s", ("DISTRIBUIDORA", "INDUSTRIA")) == []


@pytest.mark.parametrize("onde", ["dados/orgaos.json", "orgaos.html", "orgao/100001.html"])
@pytest.mark.parametrize("segredo", [ficticio.NOMES_SECRETOS["mei"], ficticio.MEI, ficticio.CPF])
def test_varredura_le_os_arquivos_e_as_paginas_dos_orgaos(tmp_path, monkeypatch, onde, segredo):
    if onde.endswith(".json"):
        original = orgaos.calcular

        def com_vazamento(*argumentos):
            indice, resumos = original(*argumentos)
            indice["extra"] = [segredo]
            return indice, resumos
        monkeypatch.setattr(orgaos, "calcular", com_vazamento)
    else:
        nome = "pagina_dos_orgaos" if onde == "orgaos.html" else "pagina_do_orgao"
        da_pagina = getattr(site, nome)
        monkeypatch.setattr(site, nome, lambda dados: da_pagina(dados).replace("</main>", f"<p>{segredo}</p></main>"))
    with pytest.raises(exportar.DadoPessoalNaSaida, match=re.escape(onde)) as erro:
        gerar.gerar(carga(MISTOS, A), cadastro(), tmp_path / "site")
    assert segredo not in str(erro.value) and list(tmp_path.iterdir()) == []


def test_o_que_a_pagina_do_orgao_nao_mostra_nao_sai_em_lugar_nenhum(tmp_path, monkeypatch):
    original = orgaos.calcular

    def com_sobra(*argumentos):
        indice, resumos = original(*argumentos)
        resumos[ORGAO]["extra"] = ["SO NA FICHA"]
        return indice, resumos
    monkeypatch.setattr(orgaos, "calcular", com_sobra)
    rodada = publicar(tmp_path, carga(MISTOS, A), cadastro())
    assert do_orgao(rodada)["extra"] == ["SO NA FICHA"] and segredos_em(tmp_path, ("SO NA FICHA",)) == []


# ---------- qualidade, compras e procedência ----------

def test_qualidade_do_orgao_e_a_do_indicador(tmp_path):
    rodada = publicar(tmp_path, carga(compras(ORGAO, 1, VINTE, marca=None) + pares_de(5), A), cadastro())
    do_indicador, = json.loads((rodada.site / "dados/qualidade.json").read_text(encoding="utf-8"))["por_unidade_compradora"]
    assert do_orgao(rodada)["qualidade"] == {nome: valor for nome, valor in do_indicador.items() if nome not in ("uasg", "nome")}
    assert "<dt>Marca</dt><dd>0,0%</dd>" in html_do(rodada) and "não é atraso" not in html_do(rodada)


def test_pagina_da_qualidade_leva_a_do_orgao(tmp_path):
    rodada = publicar(tmp_path, carga(compras(ORGAO, 1, VINTE) + pares_de(5), A), cadastro())
    pagina = (rodada.site / "qualidade.html").read_text(encoding="utf-8")
    assert '<a href="orgao/100001.html">UNIDADE 100001</a><small>100001</small>' in pagina and (rodada.site / "orgao/100001.html").is_file()
    assert qualidade.MINIMO_DE_REGISTROS == orgaos.MINIMO_DE_REGISTROS


def test_compras_recentes_levam_ao_registro_e_ao_material(tmp_path):
    registros = compras(ORGAO, 1, [10.0] * 30, dataCompra="2025-01-01") + compras(ORGAO, 50, [11.0], dataCompra="2026-06-30") \
        + compras(ORGAO, 60, [5000.0], quantidade=1.0, dataCompra="2026-06-29") + compras(
            ORGAO, 70, [12.0], dataCompra="2026-06-28", niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["pf"])
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    recentes = do_orgao(rodada)["compras_recentes"]
    assert len(recentes) == exportar.COMPRAS_RECENTES and [c["preco"] for c in recentes[:3]] == [11.0, 5000.0, 12.0]
    assert recentes[2]["fornecedor"] == {"classe": p.PESSOA_FISICA, "nome": None, "documento": None}
    assert not {"orgao", "municipio", "uf"} & set(recentes[0])
    pagina = html_do(rodada)
    tabela = pagina[pagina.index("<h2>Compras recentes</h2>"):]
    assert "As 20 mais recentes de 33" in tabela and tabela.count(f"https://{DOMINIO_DA_COMPRA}/") == 20
    assert 'metodologia.html#valor-atipico">valor atípico' in tabela and 'metodologia.html#unidade-a-conferir">unidade a conferir' in tabela
    assert '<a href="../material/500.html">MATERIAL DE EXEMPLO</a>' in tabela


@pytest.mark.parametrize("link", ["javascript:alert(1)", "https://exemplo.com/?compra=07001405900422025", f"http://{DOMINIO_DA_COMPRA}/x",
                                  f'https://{DOMINIO_DA_COMPRA}/"onclick="x', None])
def test_link_adulterado_nao_chega_a_pagina_do_orgao(tmp_path, link):
    orgao = do_orgao(publicar(tmp_path, carga(compras(ORGAO, 1, VINTE), A), cadastro()))
    for compra in orgao["compras_recentes"]:
        compra["link"] = link
    conteudo = site.pagina_do_orgao(orgao)
    assert conteudo.count("sem link") == 20 and not [a for a in Leitor(conteudo).de("a") if re.match(r"[a-z]+:|//", a["href"])]


@pytest.mark.parametrize("antes,depois", [(fornecedores.SEM_CADASTRO, cadastro("2026-12")), (cadastro("2026-12"), fornecedores.SEM_CADASTRO)],
                         ids=["so-a-nova", "so-a-mantida"])
def test_procedencia_do_orgao_cobre_as_classes_dele(tmp_path, antes, depois):
    base = publicar(tmp_path / "1", carga(MISTOS, A, dia="2026-11-13"), antes)
    segunda = publicar(tmp_path / "2", carga(NA_OUTRA_CLASSE, B, dia="2026-12-20"), depois, base.anexos)
    feito = do_orgao(segunda)
    assert (feito["coleta_inicio"][:10], feito["coleta_fim"][:10]) == ("2026-11-13", "2026-12-20")
    assert (feito["cadastro_do_cnpj"], feito["cadastros_do_cnpj"]) == (None, ["2026-12"])
    assert "Última coleta: 20/12/2026" in html_do(segunda)


# ---------- arquivos e segurança ----------

def test_indice_entra_no_manifesto_e_as_fichas_ficam_fora_do_site(tmp_path):
    rodada = publicar(tmp_path, carga(MISTOS, A), cadastro())
    no_manifesto = {a["arquivo"]: a for a in json.loads((rodada.site / "dados/manifesto.json").read_text(encoding="utf-8"))["arquivos"]}
    assert no_manifesto["dados/orgaos.json"]["sha256"] == exportar.sha256(rodada.site / "dados/orgaos.json")
    assert {a.name for a in (rodada.site / "dados").iterdir() if a.is_dir()} == {"csv", "parquet", "pdm"}
    assert {nome for nome in no_manifesto if "orgao" in nome or "fornecedor" in nome} == {"dados/orgaos.json", "dados/fornecedores.json"}
    assert {a.name for a in tmp_path.iterdir()} == {"site", "anexos"}
    assert not [a.name for a in rodada.anexos.iterdir() if "orgao" in a.name]
    assert coletar.verificar_release(rodada.anexos)["registros"] == 20 and rodada.medidas["conciliacao"]["fechou"] is True


def test_mesma_carga_da_os_mesmos_bytes_em_qualquer_ordem(tmp_path):
    registros = MISTOS + pares_de(6) + NA_OUTRA_CLASSE
    uma, outra = (publicar(tmp_path / nome, carga(lista, A, B), cadastro()) for nome, lista in (("1", registros), ("2", registros[::-1])))
    for nome in ("dados/orgaos.json", "orgaos.html", "orgao/100001.html"):
        assert (uma.site / nome).read_bytes() == (outra.site / nome).read_bytes()


def test_texto_hostil_chega_escapado_as_paginas_dos_orgaos(tmp_path):
    registros = compras(ORGAO, 1, VINTE, nomePdm=ficticio.ATAQUE, municipio=ficticio.ATAQUE_EM_ATRIBUTO, marca=f"X {ficticio.ATAQUE}",
                        siglaUnidadeFornecimento=ficticio.ATAQUE_EM_ATRIBUTO)
    for r in registros:
        r["nomeUasg"] = f"HOSPITAL {ficticio.ATAQUE}"
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    for conteudo in (html_do(rodada), (rodada.site / "orgaos.html").read_text(encoding="utf-8")):
        texto = "".join(Leitor(conteudo).texto)
        assert f"HOSPITAL {ficticio.ATAQUE}" in texto and ficticio.ATAQUE_EM_ATRIBUTO in texto
        assert ficticio.ATAQUE not in conteudo and "<img" not in conteudo and "onerror=alert(1)>" not in conteudo


def test_paginas_sem_estilo_nem_script_embutido(tmp_path):
    rodada = publicar(tmp_path, carga(MISTOS + pares_de(5), A), cadastro())
    estilo = (site.ESTATICOS / "estilo.css").read_text(encoding="utf-8")
    for nome, scripts in (("orgaos.html", ["tema.js", "orgaos.js"]), ("orgao/100001.html", ["../tema.js"])):
        conteudo = (rodada.site / nome).read_text(encoding="utf-8")
        leitor = Leitor(conteudo)
        politica, = [m["content"] for m in leitor.de("meta") if m.get("http-equiv") == "Content-Security-Policy"]
        assert politica == "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; base-uri 'none'; form-action 'none'"
        assert [m["src"] for m in leitor.de("script")] == scripts and "<style" not in conteudo
        assert not [a for _, atributos in leitor.marcas for a in atributos if a == "style" or a.startswith("on")]
        usadas = {classe for _, atributos in leitor.marcas for classe in (atributos.get("class") or "").split()}
        assert not [classe for classe in usadas if not re.search(rf"\.{classe}\b", estilo)]
        for a in leitor.de("a"):  # todo link de dentro existe, até o trecho da página
            if not a["href"].startswith("https://"):
                arquivo, _, parte = a["href"].partition("#")
                alvo = ((rodada.site / nome).parent / arquivo).resolve() if arquivo else rodada.site / nome
                assert alvo.is_file() and (not parte or f'id="{parte}"' in alvo.read_text(encoding="utf-8")), a["href"]


def test_lista_inteira_esta_na_pagina_sem_script(tmp_path):
    """O filtro só aparece se o script rodar, e o menu de todas as páginas leva à lista."""
    rodada = publicar(tmp_path, carga(compras("100001", 1, VINTE) + compras("100002", 100, VINTE), A), cadastro())
    lista = (rodada.site / "orgaos.html").read_text(encoding="utf-8")
    assert '<div class="busca" role="search" id="caixa-de-busca" hidden>' in lista
    assert "UNIDADE 100001" in lista and "UNIDADE 100002" in lista and "<tr hidden" not in lista
    # O filtro lê só as quatro primeiras colunas: "20" não pode achar quem tem 20 registros.
    assert re.findall(r'<th scope="col"[^>]*>(.*?)' + FIM_DA_CELULA, lista)[:4] == ["Unidade compradora", "Esfera", "UF", "Município"]
    assert "COLUNAS_COM_TEXTO = 4" in (site.ESTATICOS / "orgaos.js").read_text(encoding="utf-8")
    for caminho in rodada.site.rglob("*.html"):
        raiz = "../" if caminho.parent != rodada.site else ""
        assert f'<a href="{raiz}orgaos.html"' in caminho.read_text(encoding="utf-8"), caminho.name


def test_teto_do_site_conta_as_paginas_dos_orgaos(tmp_path):
    medidas = gerar.gerar(carga(MISTOS, A), cadastro(), tmp_path / "a")
    das_paginas = sum(a.stat().st_size for a in Path(tmp_path / "a").rglob("*100001*"))
    assert das_paginas > 10_000
    with pytest.raises(exportar.SiteGrandeDemais):
        gerar.gerar(carga(MISTOS, A), cadastro(), tmp_path / "b", teto=medidas["bytes_do_site"] - das_paginas)


def test_pagina_do_orgao_desambigua_ancoras_colidentes_e_material_dividido(tmp_path, monkeypatch):
    comum = {"capacidadeUnidadeFornecimento": 0.0, "siglaUnidadeMedida": None}
    registros = (
        compras(ORGAO, 1, [10.0] * 8, siglaUnidadeFornecimento="CX/10", **comum)
        + compras(ORGAO, 50, [20.0] * 6, siglaUnidadeFornecimento="CX-10", **comum)
        + compras(ORGAO, 100, [30.0] * 10, codigoItemCatalogo=101, siglaUnidadeFornecimento="UN", **comum)
    )
    for limite, pasta in ((site.DETALHES_NA_PAGINA, tmp_path / "inteiro"), (1, tmp_path / "dividido")):
        monkeypatch.setattr(site, "DETALHES_NA_PAGINA", limite)
        rodada = publicar(pasta, carga(registros, A), cadastro())
        pagina = html_do(rodada)
        links = re.findall(r'<th scope="row"><a href="([^"]+)">MATERIAL DE EXEMPLO</a><small>100, ([^<]+)</small>' + FIM_DA_CELULA, pagina)
        por_unidade = {unidade: destino for destino, unidade in links}
        assert por_unidade == {
            "CX/10": "../material/500.html#codigo-100-cx-10",
            "CX-10": "../material/500.html#codigo-100-cx-10-2",
        }
        for destino in por_unidade.values():
            arquivo, _, parte = destino.partition("#")
            alvo = ((rodada.site / "orgao" / f"{ORGAO}.html").parent / arquivo).resolve()
            assert alvo.is_file() and alvo.read_text(encoding="utf-8").count(f'id="{parte}"') == 1
        if limite == 1:
            assert (rodada.site / "material" / "500-codigo-100-cx-10.html").is_file()
            assert (rodada.site / "material" / "500-codigo-100-cx-10-2.html").is_file()
    # Chamada direta sem `destinos` mantém o fallback por `ancora()`.
    direto = site.pagina_do_orgao(do_orgao(rodada))
    assert "../material/500.html#codigo-100-cx-10" in direto


# ---------- filtro de órgãos no navegador ----------

_DOM_ORGAOS = """
const linhas = ["UNIDADE MODELO", "OUTRA UNIDADE"].map(nome => ({hidden: false, cells: [{textos: [nome]}]}));
const pecas = {busca: {value: ""}, situacao: {textContent: ""}, "caixa-de-busca": {hidden: true}};
globalThis.NodeFilter = {SHOW_TEXT: 4};
globalThis.document = {
  getElementById: id => pecas[id],
  querySelectorAll: () => linhas,
  createTreeWalker(celula) {
    let i = -1;
    return {nextNode: () => ++i < celula.textos.length, get currentNode() { return {data: celula.textos[i]}; }};
  },
};
"""


@pytest.mark.parametrize("endereco, digitados, esperado", [
    ("/orgaos.html#lista", [" "], [["/orgaos.html#lista", 0]] * 2),
    ("/orgaos.html#lista", ["modelo", ""], [["/orgaos.html#lista", 0], ["/orgaos.html?q=modelo#lista", 1], ["/orgaos.html#lista", 2]]),
    ("/orgaos.html?q=modelo#lista", [""], [["/orgaos.html?q=modelo#lista", 1], ["/orgaos.html#lista", 2]]),
    ("/orgaos.html", ["modelo", ""], [["/orgaos.html", 0], ["/orgaos.html?q=modelo", 1], ["/orgaos.html", 2]]),
])
def test_filtro_de_orgaos_preserva_a_ancora_do_endereco(endereco, digitados, esperado):
    assert enderecos_ao_digitar("orgaos.js", _DOM_ORGAOS, endereco, digitados) == esperado
