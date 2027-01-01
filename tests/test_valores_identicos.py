"""A regra de valor atípico em grupos de preços iguais ou quase iguais. Registros fictícios, sem rede.

O logaritmo de um preço, levado de volta a reais, nem sempre dá o mesmo número: 10 vira 10,000000000000002. Com os
quartis coincidentes a faixa da regra tem largura zero, e essa diferença bastava para marcar o grupo inteiro.
"""
import copy
import csv
import io
import json
import math
import pickle
import re
import socket
import sys

import pyarrow.parquet as pq
import pytest

from investigacao import estatistica, m03_amostra_itens, m05_precos, m20_referencias
from investigacao import m09_prova_de_conceito as prova
from investigacao import m22_servicos_e_referencias as m22
from observatorio import exportar, precos, servicos, site
from tests import ficticio, test_prova_de_conceito
from tests.ficticio import registro
from tests.test_observatorio_acervo import A, B, REGISTROS_DE_B, cadastro, carga, publicar
from tests.test_observatorio_site import FIM_DA_CELULA

ORGAOS = [str(300001 + i) for i in range(6)]
INVALIDOS = [None, 0.0, -10.0, math.nan, math.inf, -math.inf, True, False]
MISTO = [1e-100] * 10 + [1e100] * 10
UM_LADO = [1e-250] + [1e100] * 10 + [1e200] * 10  # só o limite de cima não cabe em reais
MUITO_MISTO = [1e-200] * 10 + [1e200] * 10        # nem os limites nem as razões cabem
VIZINHOS = [1e100] * 10 + [math.nextafter(1e100, math.inf)] * 10  # preços diferentes, com o mesmo logaritmo
MAIOR = sys.float_info.max
NAO_FINITO = re.compile(r"\b(?:nan|inf|Infinity|None)\b")
SELO, BARRA = 'class="selo atipico"', 'class="barra atipica"'


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def seis_orgaos(preco: float, **do_primeiro) -> list[dict]:
    """Seis órgãos com 20 compras cada, todas pelo mesmo preço; `do_primeiro` muda só a primeira compra."""
    registros = [registro(1 + 20 * i + j, codigoUasg=uasg, nomeUasg=f"UNIDADE {uasg}", precoUnitario=preco)
                 for i, uasg in enumerate(ORGAOS) for j in range(20)]
    registros[0].update(do_primeiro)
    return registros


def marcados(valores: list, fator: float = precos.MULTIPLO) -> list:
    limites = estatistica.limites_de_valor_atipico(valores, fator)
    return [valor for valor in valores if estatistica.e_valor_atipico(valor, limites)]


def linhas_do_grupo(valores: list, codigo: int = 100) -> list[dict]:
    """O mínimo que `precos.marcar` lê de cada linha."""
    return [{"codigo": codigo, "unidade": "UN", "preco": valor, "quantidade": 100.0, "capacidade": None,
             "criterio": m05_precos.PRECO_UNITARIO} for valor in valores]


def marcas(valores: list) -> list:
    linhas = linhas_do_grupo(valores)
    precos.marcar(linhas)
    return [linha["valor_atipico"] for linha in linhas]


def campos(conteudo, nome: str) -> list:
    """Todos os valores de um campo, em qualquer profundidade do JSON."""
    if isinstance(conteudo, list):
        return [valor for item in conteudo for valor in campos(item, nome)]
    if isinstance(conteudo, dict):
        return [valor for chave, item in conteudo.items() for valor in ([item] if chave == nome else campos(item, nome))]
    return []


def jsons_de(site) -> dict:
    return {a.relative_to(site).as_posix(): json.loads(a.read_text(encoding="utf-8")) for a in site.rglob("*.json")}


def htmls_de(site) -> dict[str, str]:
    return {a.relative_to(site).as_posix(): a.read_text(encoding="utf-8") for a in site.rglob("*.html")}


# ---------- a regra ----------

@pytest.mark.parametrize("fator", [1.5, 3.0])
@pytest.mark.parametrize("preco", [1.0, 10.0, 50.0])
def test_precos_identicos_nao_sao_atipicos(preco, fator):
    assert marcados([preco] * 120, fator) == []


def test_dez_mil_grupos_constantes_de_um_centavo_a_cem_reais():
    linhas = [linha for centavos in range(1, 10001) for linha in linhas_do_grupo([centavos / 100] * 20, centavos)]
    precos.marcar(linhas)
    assert len(precos.por_grupo(linhas)) == 10000
    assert all(linha["valor_atipico"] is False for linha in linhas)
    assert [c for c in range(1, 10001) if marcados([c / 100] * 20, estatistica.FATOR)] == []


@pytest.mark.parametrize("quantos,esperado", [(19, None), (20, False), (21, False)])
def test_minimo_de_vinte_precos_validos(quantos, esperado):
    assert marcas([10.0] * quantos) == [esperado] * quantos
    # Preço inválido não completa o grupo nem recebe marca.
    assert marcas([10.0] * quantos + INVALIDOS) == [esperado] * quantos + [None] * len(INVALIDOS)
    limites = estatistica.limites_de_valor_atipico([10.0] * quantos + INVALIDOS)
    assert (limites is None) is (esperado is None)
    assert not any(estatistica.e_valor_atipico(preco, limites) for preco in INVALIDOS)


@pytest.mark.parametrize("invalido", INVALIDOS)
def test_um_preco_invalido_nao_completa_o_grupo_nem_e_marcado(invalido):
    assert estatistica.limites_de_valor_atipico([10.0] * 19 + [invalido]) is None
    assert marcas([10.0] * 19 + [invalido]) == [None] * 20
    assert not estatistica.e_valor_atipico(invalido, (9.0, 11.0))
    contas = m05_precos.estatisticas({"UN": [10.0] * 20 + [invalido]})
    assert (contas["precos_avaliados_pela_regra"], contas["valores_atipicos"]) == (20, 0)


@pytest.mark.parametrize("valor", [math.inf, -math.inf, math.nan, True])
def test_a_entrada_continua_recusando_preco_que_nao_e_numero_finito(valor):
    with pytest.raises(precos.ContratoInvalido, match="precoUnitario"):
        precos.normalizar(registro(1, precoUnitario=valor))


@pytest.mark.parametrize("quantos,esperado", [(19, None), (20, True), (21, True)])
def test_o_preco_diferente_conta_para_o_minimo(quantos, esperado):
    assert marcas([10.0] * (quantos - 1) + [1000.0])[-1] is esperado


@pytest.mark.parametrize("preco", [0.05, 1.0, 10.0, 50.0, 99.9])
def test_quartis_coincidentes_ainda_marcam_um_centavo_de_diferenca(preco):
    """Com os quartis iguais a faixa tem largura zero: o que é diferente fica fora dela, e o que é igual, dentro."""
    abaixo, acima = preco - 0.01, preco + 0.01
    assert marcados([preco] * 30 + [abaixo, acima]) == [abaixo, acima]


@pytest.mark.parametrize("preco", [1e-6, 0.0001, 0.01, 7.3, 123456.78, 1e9, 1e15])
def test_precos_extremos(preco):
    assert marcados([preco] * 25) == []
    assert marcados([preco] * 25 + [preco / 1000, preco * 1000]) == [preco / 1000, preco * 1000]


def test_grupo_variavel_marca_so_o_que_passa_da_faixa_de_cada_multiplo():
    # Quartis 11 e 13: com 3, a faixa vai de 6,66 a 21,46; com 1,5, de 8,56 a 16,70.
    base = [10.0 + i % 5 for i in range(100)]
    assert marcados(base) == marcados(base, 1.5) == []
    extras = [6.0, 7.0, 20.0, 23.0]
    assert marcados(base + extras) == [6.0, 23.0]
    assert marcados(base + extras, 1.5) == extras


def test_a_desigualdade_e_estrita_e_a_faixa_nao_e_arredondada():
    limites = estatistica.limites_de_valor_atipico([10.0] * 10 + [20.0] * 10, 0)
    assert limites.em_log == (math.log(10), math.log(20))
    assert not estatistica.e_valor_atipico(10.0, limites) and not estatistica.e_valor_atipico(20.0, limites)
    assert estatistica.e_valor_atipico(10.0 - 1e-9, limites) and estatistica.e_valor_atipico(20.0 + 1e-9, limites)


def test_a_faixa_para_exibir_continua_em_reais():
    limites = estatistica.limites_de_valor_atipico([10.0] * 20)
    assert len(limites) == 2 and list(limites) == pytest.approx([10.0, 10.0])


@pytest.mark.parametrize("fator", [1.5, 3.0])
def test_limite_que_nao_cabe_em_reais_nao_impede_a_classificacao(fator):
    """O limite existe em logaritmo, mas passa do maior número que um float guarda, ou fica abaixo do menor."""
    limites = estatistica.limites_de_valor_atipico(MISTO, fator)
    aiq = math.log(1e100) - math.log(1e-100)
    assert limites.em_log == pytest.approx((math.log(1e-100) - fator * aiq, math.log(1e100) + fator * aiq))
    assert marcados(MISTO, fator) == []
    assert tuple(limites) == (None, None) and json.dumps(limites, allow_nan=False) == "[null, null]"
    # O mesmo preço num grupo constante tem os dois limites em reais.
    constante = estatistica.limites_de_valor_atipico([1e100] * 20, fator)
    assert marcados([1e100] * 20, fator) == [] and list(constante) == pytest.approx([1e100, 1e100])


def test_com_um_limite_so_em_reais_o_outro_lado_ainda_marca():
    assert marcados(UM_LADO) == [1e-250]
    limites = estatistica.limites_de_valor_atipico(UM_LADO, precos.MULTIPLO)
    inferior, superior = limites
    assert inferior == pytest.approx(1e-200, rel=1e-12, abs=0.0) and superior is None
    # A faixa relida do JSON é um par comum, em reais: None é um lado sem limite.
    relida = json.loads(json.dumps(limites, allow_nan=False))
    assert [preco for preco in UM_LADO if estatistica.e_valor_atipico(preco, relida)] == [1e-250]


@pytest.mark.parametrize("limites", [(9.0, 11.0), [9.0, 11.0]])
def test_faixa_comum_em_reais_continua_valendo(limites):
    assert [preco for preco in (8.99, 9.0, 10.0, 11.0, 11.01) if estatistica.e_valor_atipico(preco, limites)] == [8.99, 11.01]
    assert not estatistica.e_valor_atipico(0.01, (0.0, 11.0))


@pytest.mark.parametrize("copiar", [copy.copy, copy.deepcopy, *(
    lambda limites, protocolo=protocolo: pickle.loads(pickle.dumps(limites, protocolo)) for protocolo in range(pickle.HIGHEST_PROTOCOL + 1))])
@pytest.mark.parametrize("valores", [[10.0] * 20, MISTO])
def test_copia_dos_limites_guarda_o_logaritmo(copiar, valores):
    limites = estatistica.limites_de_valor_atipico(valores)
    copia = copiar(limites)
    assert type(copia) is type(limites) and copia == limites and copia.em_log == limites.em_log
    assert not any(estatistica.e_valor_atipico(preco, copia) for preco in valores)


@pytest.mark.parametrize("limites,texto", [
    ((5.0, 20.0), "Abaixo de R$ 5,00 ou acima de R$ 20,00"), ((5.0, None), "Abaixo de R$ 5,00"), ((None, 20.0), "Acima de R$ 20,00"),
    ((None, None), "Além dos limites da regra, que aqui não cabem em reais"), (None, "Há poucos preços nesta unidade para aplicar a regra")])
def test_texto_da_faixa_na_medicao(limites, texto):
    assert prova.texto_da_faixa(limites) == texto


# ---------- razões que não cabem num float ----------

def test_razao_que_nao_cabe_fica_vazia_e_o_resumo_vai_para_json():
    um_lado, muito_misto = estatistica.resumo(UM_LADO), estatistica.resumo(MUITO_MISTO)
    assert um_lado["razao_max_min"] is None and um_lado["razao_q3_q1"] == pytest.approx(1e100)
    assert muito_misto["razao_max_min"] is muito_misto["razao_q3_q1"] is None
    assert (muito_misto["minimo"], muito_misto["maximo"]) == (1e-200, 1e200)
    json.dumps([um_lado, muito_misto], allow_nan=False)
    comum = estatistica.resumo([10.0] * 10 + [20.0] * 10)
    assert comum["razao_max_min"] == comum["razao_q3_q1"] == 2.0


def test_razao_vazia_conta_como_a_maior_nos_quantis():
    razoes = estatistica.em_ordem([3.0, None, 1.0, 2.0, None])
    assert razoes == [1.0, 2.0, 3.0, None, None]
    assert [estatistica.quantil(razoes, fracao) for fracao in (0, 0.25, 0.5, 0.75, 1)] == [1.0, 2.0, 3.0, None, None]
    assert estatistica.quantil([1.0, None], 0.5) is None
    assert m20_referencias.quartis([2.0, None, 1.0]) == {"n": 3, "minimo": 1.0, "q1": 1.5, "mediana": 2.0, "q3": None, "maximo": None}
    assert m20_referencias.quartis([3, 1, 2], 0) == {"n": 3, "minimo": 1, "q1": 2.0, "mediana": 2.0, "q3": 2.0, "maximo": 3}


def test_medicoes_ordenam_e_arredondam_com_razao_vazia():
    grupos = {(1, "UN"): [10.0] * 10 + [20.0] * 10, (2, "UN"): MUITO_MISTO, (3, "UN"): [10.0] * 10 + [30.0] * 10, (4, "UN"): [1.0]}
    dispersao = m03_amostra_itens.dispersao_dos_precos(grupos)
    assert [(linha["codigo"], linha["razao_max_min"], linha["razao_q3_q1"]) for linha in dispersao] \
        == [(1, 2.0, 2.0), (2, None, None), (3, 3.0, 3.0)]
    contas = m03_amostra_itens.resumo_da_dispersao(dispersao)
    assert contas["razao_max_min"] == {"mediana": 3.0, "q3": None, "maxima": None}
    assert contas["razao_q3_q1"] == {"mediana": 3.0, "q3": None}
    assert [linha["codigo"] for linha in contas["dez_grupos_mais_dispersos"]] == [2, 3, 1]
    json.dumps(contas, allow_nan=False)
    assert m03_amostra_itens.resumo_da_dispersao([]) == {"razao_max_min": None, "razao_q3_q1": None, "dez_grupos_mais_dispersos": []}

    maiores = m05_precos.estatisticas(grupos)["unidades"][:3]
    assert m05_precos.razoes_dos_maiores_grupos(maiores) == {
        "razao_max_min_no_maior_grupo": {"mediana": 3.0, "q3": None, "maxima": None},
        "razao_q3_q1_no_maior_grupo": {"mediana": 3.0, "q3": None}}
    assert m05_precos.razoes_dos_maiores_grupos([]) == {"razao_max_min_no_maior_grupo": None, "razao_q3_q1_no_maior_grupo": None}


def test_medicao_da_dispersao_so_usa_precos_validos():
    grupos = {(1, "UN"): [10.0] * 19 + [math.inf], (2, "UN"): [math.inf] * 20, (3, "UN"): [10.0] * 20 + [math.inf, 0.0, None]}
    linha, = m03_amostra_itens.dispersao_dos_precos(grupos)
    assert linha == {"codigo": 3, "unidade": "UN", "n": 20, "razao_max_min": 1.0, "razao_q3_q1": 1.0, "valores_atipicos": 0}


def servicos_lidos(com_uma: float, com_mais: float) -> list:
    """Vinte preços com quantidade 1 e vinte com quantidade 2, cada um de uma compra."""
    return [servicos.PrecoDeServico(i, str(i), 1, "2026-01-15", com_uma if i < 20 else com_mais, 1.0 if i < 20 else 2.0, None,
                                    m05_precos.PRECO_UNITARIO, "PA", "1", "F") for i in range(40)]


@pytest.mark.parametrize("com_uma,com_mais,razao", [(1e200, 1e-200, None), (30.0, 10.0, 3.0), (1e-200, 1e200, 0.0)])
def test_razao_entre_medianas_de_servico_vai_para_json(com_uma, com_mais, razao):
    grupo, = m22.descrever_grupos(servicos_lidos(com_uma, com_mais))
    assert grupo["mediana_com_quantidade_1_sobre_a_dos_outros"] == razao
    json.dumps(grupo, allow_nan=False)


def test_quartis_tratam_infinito_como_razao_que_nao_cabe():
    assert m20_referencias.quartis([1.0, math.inf, 2.0]) == {"n": 3, "minimo": 1.0, "q1": 1.5, "mediana": 2.0, "q3": None, "maximo": None}
    assert estatistica.razao_finita(1.0, 0.0) is None and estatistica.razao_finita(3.0, 2.0) == 1.5


def test_servico_com_razao_vazia_varia_demais():
    variacao = servicos.medir_variacao((str(i), preco) for i, preco in enumerate(MUITO_MISTO))
    assert variacao.entre_precos is variacao.entre_compras is None
    assert servicos.motivo_do_grupo(variacao) == servicos.VARIA_ENTRE_PRECOS
    assert servicos.motivo_do_grupo(variacao._replace(entre_precos=1.0)) == servicos.VARIA_ENTRE_COMPRAS
    lidos = [servicos.PrecoDeServico(i, str(i), 1, "2026-01-15", preco, 2.0, None, m05_precos.PRECO_UNITARIO, "PA", "1", "F")
             for i, preco in enumerate(MUITO_MISTO)]
    grupo, = m22.descrever_grupos(lidos)
    assert grupo["todos"]["entre_precos"] is None and grupo["todos"]["maximo_sobre_minimo_em_potencia_de_10"] == 400.0
    json.dumps(grupo, allow_nan=False)


# ---------- o eixo dos gráficos ----------

def test_eixo_usa_o_limite_que_existe_e_o_preco_onde_nao_ha():
    valores = [0.01] + [10.0] * 10 + [20.0] * 10 + [9000.0]
    limites = estatistica.limites_de_valor_atipico(valores)
    assert estatistica.extremos_do_eixo(valores, limites) == (limites[0] / 2, limites[1] * 2)
    assert estatistica.extremos_do_eixo(valores, (None, 30.0)) == (0.01, 60.0)
    assert estatistica.extremos_do_eixo(valores, (8.0, None)) == (4.0, 9000.0)
    # Sem limites, valem os quartis: 7,75 e 40.
    assert estatistica.extremos_do_eixo([1.0, 10.0, 20.0, 100.0], None) == (3.875, 80.0)


@pytest.mark.parametrize("valores", [
    MISTO, UM_LADO, MUITO_MISTO, [1e-5] * 10 + [1e305] * 10, [1e-320] * 10 + [1e308] * 10, [5e-324] * 10 + [MAIOR] * 10, VIZINHOS,
    [MAIOR] * 20, [5e-324] * 20, [1e-200] * 20, [10.0] * 20])
def test_graficos_com_precos_extremos_so_tem_numeros_finitos(valores):
    # Quatro meses de cinco preços ou mais, para a página ter também o gráfico da evolução.
    linhas = prova.preparar([test_prova_de_conceito.registro(numero, precoUnitario=preco, dataCompra=f"2026-{1 + numero % 4:02d}-15")
                             for numero, preco in enumerate(valores)])
    marcadas = sum(linha["atipico"] for linha in linhas)
    assert marcadas == len(marcados(valores, 1.5))
    pagina = prova.pagina(999999, "ITEM", linhas, "2026-11-13T00:00:00Z")
    assert f"<dt>Valores atípicos</dt><dd>{marcadas}</dd>" in pagina and pagina.count("<svg") == 2
    assert not NAO_FINITO.search(pagina)


TEXTO_DO_SVG = re.compile(r'<text(?: class="\w+")? x="([-\d.]+)" y="[-\d.]+"(?: text-anchor="(\w+)")?>([^<]*)</text>')


def fora_da_area(grafico: str) -> list[str]:
    """Textos que passam da largura do gráfico do site, pela largura aproximada de cada letra em 12 px."""
    fora = []
    for x, ancora, texto in TEXTO_DO_SVG.findall(grafico):
        largura = sum(3.4 if letra in " .,\xa0" else 4.6 if letra in "⁻⁰¹²³⁴⁵⁶⁷⁸⁹" else 6.8 for letra in texto)
        inicio = float(x) - {"end": largura, "middle": largura / 2}.get(ancora, 0)
        if inicio < 0 or inicio + largura > site.LARGURA:
            fora.append(texto)
    return fora


def grupo_do_site(valores: list) -> dict:
    """O que os dois gráficos do site leem, como a exportação grava. As compras se dividem em quatro meses."""
    linhas = [{**linha, "data": f"2026-{1 + i % 4:02d}-15"} for i, linha in enumerate(linhas_do_grupo(valores))]
    precos.marcar(linhas)
    return json.loads(json.dumps({
        "resumo": exportar._resumo_dos_precos(valores), "por_mes": exportar._meses(linhas),
        "distribuicao": exportar.distribuicao(linhas, estatistica.limites_de_valor_atipico(valores, precos.MULTIPLO)),
        "valores_atipicos": sum(linha["valor_atipico"] for linha in linhas)}, allow_nan=False))


@pytest.mark.parametrize("valores", [
    MISTO, UM_LADO, MUITO_MISTO, [0.1] * 10 + [1e308] * 10, [1e-5] * 10 + [1e305] * 10, [1e-320] * 10 + [1e308] * 10,
    [5e-324] * 10 + [MAIOR] * 10, [1e300] * 10 + [MAIOR] * 10, [1e-200] * 10 + [1.2e-200] * 10, [1e200] * 10 + [1.2e200] * 10])
def test_site_desenha_a_distribuicao_de_qualquer_intervalo_positivo(valores):
    grupo = grupo_do_site(valores)
    faixas = grupo["distribuicao"]["faixas"]
    assert sum(sum(faixa) for faixa in faixas) == len(valores) and sum(faixa[1] for faixa in faixas) == grupo["valores_atipicos"]
    baixo, alto = grupo["distribuicao"]["eixo"]
    limites = estatistica.limites_das_faixas(baixo, alto, len(faixas))
    assert 0 < baixo == limites[0] and limites[-1] == alto and limites == sorted(limites)
    grafico = site.grafico_da_distribuicao(grupo, 1)
    assert not NAO_FINITO.search(grafico) and fora_da_area(grafico) == []


@pytest.mark.parametrize("valores", [VIZINHOS, [MAIOR] * 20, [1e-200] * 20, [10.0] * 20])
def test_site_nao_desenha_distribuicao_de_um_logaritmo_so(valores):
    assert grupo_do_site(valores)["distribuicao"] is None


@pytest.mark.parametrize("eixo", [[7.0, 61.0 * 2 ** 40], [0.1, 1e308], [2.5, 40.0]])
def test_faixas_terminam_nas_pontas_do_eixo(eixo):
    limites = estatistica.limites_das_faixas(*eixo, 24)
    assert [limites[0], limites[-1]] == eixo and len(limites) == 25 and all(a < b for a, b in zip(limites, limites[1:]))


def distribuicao_de(valores: list) -> dict:
    """A distribuição com o eixo do menor ao maior preço, como no grupo em que nenhum limite da regra cabe em reais."""
    return json.loads(json.dumps(exportar.distribuicao([{"preco": preco, "valor_atipico": False} for preco in valores], (None, None))))


EIXO_DE_20 = estatistica.limites_das_faixas(3.0, 700.0, exportar.FAIXAS_DA_DISTRIBUICAO)


@pytest.mark.parametrize("valores", [
    [1e-7] * 5 + [4e-7] + [1.4e-6] * 5, [1e-100] * 5 + [1.00000004e-100] + [1.0000001e-100] * 5, EIXO_DE_20,
    [0.1234567, 0.2, 0.31, 0.5, 0.77, 1.1, 1.9, 2.3456789], [1e15] * 5 + [1.002e15] + [1.004e15] * 5, [1e-320, 1.3e-320, 1.7e-320] * 3 + [2e-320],
    [1e100, 1e100 * (1 + 1e-13)] * 5])
def test_cada_preco_esta_na_faixa_que_o_site_mostra(valores):
    distribuicao = distribuicao_de(valores)
    assert distribuicao["eixo"] == [min(valores), max(valores)]
    limites = estatistica.limites_das_faixas(*distribuicao["eixo"], len(distribuicao["faixas"]))
    ultima = len(limites) - 2
    esperado = [sum(inicio <= preco < fim or (i == ultima and preco == fim) for preco in valores)
                for i, (inicio, fim) in enumerate(zip(limites, limites[1:]))]
    assert [comuns for comuns, _ in distribuicao["faixas"]] == esperado and sum(esperado) == len(valores)


def test_o_que_passa_do_eixo_fica_nas_pontas():
    linhas = [{"preco": preco, "valor_atipico": preco in (0.01, 9000.0)} for preco in [0.01] + [10.0] * 9 + [20.0] * 9 + [9000.0]]
    distribuicao = exportar.distribuicao(linhas, (5.0, 40.0))
    assert (distribuicao["eixo"], distribuicao["abaixo"], distribuicao["acima"]) == ([2.5, 80.0], True, True)
    assert distribuicao["faixas"][0] == [0, 1] and distribuicao["faixas"][-1] == [0, 1]


# ---------- rótulos das faixas ----------

@pytest.mark.parametrize("formatar", [prova.reais, site.preco])
def test_limites_distintos_nao_ficam_com_o_mesmo_texto(formatar):
    assert prova.rotulos_distintos([2.5, 10.0, 40.0], formatar) == [formatar(valor) for valor in (2.5, 10.0, 40.0)]
    assert prova.rotulos_distintos([1e15, 1.004e15, 2e15], formatar) == ["R$ 1,000 × 10¹⁵", "R$ 1,004 × 10¹⁵", "R$ 2,00 × 10¹⁵"]
    assert prova.rotulos_distintos([1e-100, 1.001e-100], formatar) == ["R$ 1,000 × 10⁻¹⁰⁰", "R$ 1,001 × 10⁻¹⁰⁰"]
    assert prova.rotulos_distintos([10.0, 10.001, 11.0], formatar) == ["R$ 10,000", "R$ 10,001", "R$ 11,00"]
    assert prova.rotulos_distintos([10.0, 10.0], formatar) == ["R$ 10,00"] * 2


@pytest.mark.parametrize("valores", [[1e15] * 10 + [1.004e15] * 10, [1e-100] * 10 + [1.0000001e-100] * 10, [1e-7] * 10 + [1.4e-6] * 10])
def test_barras_e_tabela_distinguem_as_faixas(valores):
    grupo = {"distribuicao": distribuicao_de(valores), "resumo": exportar._resumo_dos_precos(valores), "valores_atipicos": 0}
    do_site = site.grafico_da_distribuicao(grupo, 1)
    da_medicao = prova.histograma([{"preco": preco, "atipico": False} for preco in valores], (None, None))
    titulos = re.findall(r"<title>(R\$ [^:<]*) a (R\$ [^:<]*): 10 preços", do_site + da_medicao)
    assert len(titulos) == 4 and all(inicio != fim for inicio, fim in titulos)
    for inicio, fim in titulos[:2]:
        assert re.search(re.escape(f">{inicio} a {fim}") + FIM_DA_CELULA, do_site[do_site.index("<table"):])


@pytest.mark.parametrize("valores", [[40e6] * 10 + [45e6] * 10, [10.0] * 10 + [10.5] * 10, [1e13] * 10 + [1.2e13] * 10, [1.0] * 10 + [1000.0] * 10])
def test_rotulos_das_pontas_cabem_na_distribuicao(valores):
    grupo = {"distribuicao": distribuicao_de(valores), "resumo": exportar._resumo_dos_precos(valores), "valores_atipicos": 0}
    assert fora_da_area(site.grafico_da_distribuicao(grupo, 1)) == []


@pytest.mark.parametrize("menor,maior", [(1e-320, 2e-320), (5e-324, 1e-323), (1e-310, 1.1e-310), (1e308, MAIOR), (10.0, 20.0)])
def test_medianas_distintas_ficam_em_alturas_distintas(menor, maior):
    meses = [{"mes": f"2026-{mes:02d}", "precos": 5, "q1": valor, "mediana": valor, "q3": valor}
             for mes, valor in enumerate((menor, maior, menor, maior), 1)]
    grafico = site.grafico_da_evolucao({"por_mes": meses}, 1)
    alturas = [float(y) for y in re.findall(r'<circle class="ponto" cx="[-\d.]+" cy="([-\d.]+)"', grafico)]
    assert alturas[0] == alturas[2] > alturas[1] == alturas[3] and alturas[0] - alturas[1] > 40
    linhas = [float(y) for y in re.findall(r'<line class="grade" [^>]*y1="([-\d.]+)"', grafico)]
    assert len(linhas) >= 2 and all(site.TOPO <= y <= site.BASE for y in linhas) and fora_da_area(grafico) == []


@pytest.mark.parametrize("valores", [[5e-324] * 20, [1e-320] * 20, [1e-100] * 20, [1e-9] * 20, [1e14] * 20, [1e200] * 20, [MAIOR] * 20,
                                     MISTO, [1e-100] * 10 + [1.2e-100] * 10])
def test_evolucao_do_site_fica_na_area_do_grafico(valores):
    grafico = site.grafico_da_evolucao(grupo_do_site(valores), 1)
    pontos = [(float(x), float(y)) for x, y in re.findall(r'<circle class="ponto" cx="([-\d.]+)" cy="([-\d.]+)"', grafico)]
    assert len(pontos) == 4 and [x for x, _ in pontos] == sorted({x for x, _ in pontos})
    assert all(72 <= x <= site.DIREITA and site.TOPO <= y <= site.BASE for x, y in pontos)
    linhas = [float(y) for y in re.findall(r'<line class="grade" [^>]*y1="([-\d.]+)"', grafico)]
    assert linhas and all(site.TOPO <= y <= site.BASE for y in linhas)
    assert not NAO_FINITO.search(grafico) and fora_da_area(grafico) == []


def test_evolucao_da_medicao_nao_estoura_na_ultima_marca():
    q1 = 1.5 * math.ulp(MAIOR) / 0.95
    grafico = prova.evolucao([{"mes": f"2026-{mes:02d}", "n": 5, "q1": q1, "mediana": 1e308, "q3": MAIOR} for mes in (1, 2, 3)])
    assert not NAO_FINITO.search(grafico)
    alturas = [float(y) for y in re.findall(r'<line class="grade" [^>]*y1="([-\d.]+)"', grafico)]
    assert alturas == [210.0, 115.0, 20.0]


def test_barra_do_preco_constante_fica_na_mediana():
    for preco in (5e-324, 10.0, MAIOR):
        grafico = prova.histograma([{"preco": preco, "atipico": False}] * 20, None)
        (x, largura), = re.findall(r'<rect class="barra" x="([\d.]+)" y="[\d.]+" width="([\d.]+)"', grafico)
        mediana, = re.findall(r'<line class="marca forte" x1="([\d.]+)"', grafico)
        assert float(x) - 1.1 <= float(mediana) <= float(x) + float(largura) + 1.1  # cada barra deixa 1 de folga de cada lado
        if preco == 5e-324:  # um ponto só no eixo: a barra do meio, com a mediana no centro dela
            assert float(x) + float(largura) / 2 == pytest.approx(float(mediana), abs=0.1)


def test_barras_vao_de_uma_ponta_a_outra_do_eixo():
    linhas = [{"preco": preco, "atipico": False} for preco in [1e-320] * 10 + [1e308] * 10]
    grafico = prova.histograma(linhas, (None, None))
    primeira, ultima = re.findall(r"<title>(R\$ .*?) a (R\$ .*?): 10 preços", grafico)
    assert primeira[0] == prova.reais(1e-320) and ultima[1] == prova.reais(1e308)


# ---------- valores muito pequenos ou muito grandes ----------

@pytest.mark.parametrize("valor,no_site,na_medicao", [
    (0.0, "R$ 0,00", "R$ 0,0000"), (0.24, "R$ 0,24", "R$ 0,2400"), (0.0001, "R$ 0,0001", "R$ 0,0001"), (10.0, "R$ 10,00", "R$ 10,00"),
    (1e-05, "R$ 0,00001", "R$ 0,000010"), (1e-06, "R$ 0,000001", "R$ 0,000001"),
    (999999999999999.0, "R$ 999.999.999.999.999,00", "R$ 999.999.999.999.999,00"), (MAIOR, "R$ 1,80 × 10³⁰⁸", "R$ 1,80 × 10³⁰⁸"),
    (1.234e-09, "R$ 1,23 × 10⁻⁹", "R$ 1,23 × 10⁻⁹"), (1e-200, "R$ 1,00 × 10⁻²⁰⁰", "R$ 1,00 × 10⁻²⁰⁰")])
def test_preco_muito_pequeno_nao_vira_zero(valor, no_site, na_medicao):
    assert (site.preco(valor), prova.reais(valor)) == (no_site, na_medicao)


@pytest.mark.parametrize("valor,texto", [
    (0.0, "R$ 0,00"), (0.5, "R$ 0,50"), (20.0, "R$ 20"), (2500.0, "R$ 2.500"), (5e7, "R$ 50.000.000"),
    (1e8, "1×10⁸"), (1.25e100, "1,25×10¹⁰⁰"), (5e-200, "5×10⁻²⁰⁰")])
def test_rotulo_do_eixo_so_encolhe_quando_nao_cabe(valor, texto):
    assert site.preco_no_eixo(valor) == texto


def test_exportacao_so_muda_o_que_seis_casas_zerariam():
    assert [exportar._preco(valor) for valor in (0.0, 10.123456789, 0.0000014, 1 / 3)] == [0.0, 10.123457, 0.000001, 0.333333]
    assert exportar._preco(1.23456789e-100) == 1.234568e-100 and exportar._preco(5e-324) == 5e-324


# ---------- o site gerado ----------

@pytest.mark.parametrize("preco,texto", [(1.0, "R$ 1,00"), (10.0, "R$ 10,00"), (50.0, "R$ 50,00")])
def test_site_com_120_compras_iguais_nao_mostra_valor_atipico(tmp_path, preco, texto):
    rodada = publicar(tmp_path, carga(seis_orgaos(preco), A), cadastro())
    assert (rodada.medidas["precos_avaliados_pelas_regras"], rodada.medidas["valores_atipicos"]) == (120, 0)

    dados = jsons_de(rodada.site)
    codigo, = dados["dados/pdm/500.json"]["codigos"]
    grupo, = codigo["unidades"]
    assert grupo["resumo"]["precos"] == 120 and grupo["valores_atipicos"] == 0  # zero, e não None: o grupo é avaliado
    assert grupo["faixa_da_regra"] == [preco, preco]
    for uasg in ORGAOS:
        dados[uasg] = ficticio.ficha(rodada.tratados, "orgao", uasg)
        comparacao, = dados[uasg]["comparacoes"]
        assert (comparacao["precos"], comparacao["valores_atipicos"]) == (20, 0)
    assert {valor for conteudo in dados.values() for valor in campos(conteudo, "valores_atipicos")} == {0}
    assert {valor for conteudo in dados.values() for valor in campos(conteudo, "valor_atipico") if not isinstance(valor, str)} == {False}

    paginas = htmls_de(rodada.site)
    assert "<dt>Valores atípicos</dt><dd>0</dd>" in paginas["material/500.html"]
    assert texto in paginas["material/500.html"].replace("\N{NO-BREAK SPACE}", " ")
    assert {f"orgao/{uasg}.html" for uasg in ORGAOS} <= set(paginas)
    assert [nome for nome, pagina in paginas.items() if SELO in pagina or BARRA in pagina] == []

    planilha = csv.DictReader(io.StringIO((rodada.site / "dados/csv/500.csv").read_text(encoding="utf-8-sig"), newline=""), delimiter=";")
    assert [linha["valor_atipico"] for linha in planilha] == ["não"] * 120
    parquet, = rodada.site.rglob("*.parquet")
    assert pq.ParquetFile(parquet).read(columns=["valor_atipico"]).to_pydict() == {"valor_atipico": [False] * 120}


def test_site_continua_mostrando_o_valor_genuinamente_atipico(tmp_path):
    registros = seis_orgaos(10.0, precoUnitario=1000.0)
    for i, r in enumerate(registros[1:]):
        r["precoUnitario"] = 10.0 + i % 5
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert (rodada.medidas["precos_avaliados_pelas_regras"], rodada.medidas["valores_atipicos"]) == (120, 1)
    grupo = jsons_de(rodada.site)["dados/pdm/500.json"]["codigos"][0]["unidades"][0]
    assert grupo["valores_atipicos"] == 1 and sum(faixa[1] for faixa in grupo["distribuicao"]["faixas"]) == 1
    paginas = htmls_de(rodada.site)
    assert "<dt>Valores atípicos</dt><dd>1</dd>" in paginas["material/500.html"] and BARRA in paginas["material/500.html"]
    assert [uasg for uasg in ORGAOS if SELO in paginas[f"orgao/{uasg}.html"]] == ORGAOS[:1]


def test_site_com_limites_que_nao_cabem_em_reais(tmp_path):
    registros = seis_orgaos(1e-100)
    for r in registros[60:]:
        r["precoUnitario"] = 1e100
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    assert (rodada.medidas["precos_avaliados_pelas_regras"], rodada.medidas["valores_atipicos"]) == (120, 0)
    grupo = jsons_de(rodada.site)["dados/pdm/500.json"]["codigos"][0]["unidades"][0]
    assert grupo["faixa_da_regra"] == [None, None] and grupo["valores_atipicos"] == 0
    pagina = htmls_de(rodada.site)["material/500.html"]
    assert "<dt>Valores atípicos</dt><dd>0</dd>" in pagina and SELO not in pagina and "não são calculadas" not in pagina


def test_site_mostra_o_limite_muito_pequeno_que_marcou_o_preco(tmp_path):
    registros = [registro(1 + i, precoUnitario=preco) for i, preco in enumerate(UM_LADO)]
    rodada = publicar(tmp_path, carga(registros, A), cadastro())
    grupo = jsons_de(rodada.site)["dados/pdm/500.json"]["codigos"][0]["unidades"][0]
    assert grupo["valores_atipicos"] == 1
    assert grupo["faixa_da_regra"] == [pytest.approx(1e-200, rel=1e-12, abs=0.0), None]
    pagina = htmls_de(rodada.site)["material/500.html"]
    assert "valor atípico é o que fica abaixo de R$ 1,00 × 10⁻²⁰⁰. " in pagina and not NAO_FINITO.search(pagina)
    limites = estatistica.limites_de_valor_atipico(UM_LADO, precos.MULTIPLO)
    assert prova.texto_da_faixa(limites) == "Abaixo de R$ 1,00 × 10⁻²⁰⁰"


@pytest.mark.parametrize("preco", [1e-100, MAIOR])
def test_site_com_precos_iguais_e_extremos(tmp_path, preco):
    rodada = publicar(tmp_path, carga(seis_orgaos(preco), A), cadastro())
    grupo = jsons_de(rodada.site)["dados/pdm/500.json"]["codigos"][0]["unidades"][0]
    assert grupo["valores_atipicos"] == 0 and all(limite is None or limite > 0 for limite in grupo["faixa_da_regra"])
    resumo = grupo["resumo"]
    assert resumo["minimo"] == resumo["q1"] == resumo["mediana"] == resumo["q3"] == resumo["maximo"] == preco
    assert {mes["mediana"] for mes in grupo["por_mes"]} == {uf["mediana"] for uf in grupo["por_uf"]} == {preco}
    if preco < 1:
        assert grupo["faixa_da_regra"] == [preco, preco]
    paginas = htmls_de(rodada.site)
    assert [nome for nome, pagina in paginas.items() if SELO in pagina or NAO_FINITO.search(pagina)] == []
    assert f"<dt>Mediana</dt><dd>{site.preco(preco)}</dd>" in paginas["material/500.html"]
    assert "R$ 0,00" not in paginas["material/500.html"]


@pytest.mark.parametrize("faixa,texto", [
    ([5.0, 20.0], "abaixo de R$ 5,00 ou acima de R$ 20,00"), ([5.0, None], "abaixo de R$ 5,00"), ([None, 20.0], "acima de R$ 20,00")])
def test_texto_da_faixa_so_cita_o_limite_que_existe_em_reais(faixa, texto):
    assert site._texto_da_faixa(faixa).replace(" ", " ") == texto


def test_classe_mantida_perde_a_marca_que_a_versao_anterior_gravou(tmp_path, monkeypatch):
    with monkeypatch.context() as antes:
        antes.setattr(estatistica, "e_valor_atipico", lambda preco, limites: limites is not None)
        base = publicar(tmp_path / "antes", carga(seis_orgaos(10.0), A), cadastro())
    assert base.medidas["valores_atipicos"] == 120
    rodada = publicar(tmp_path / "depois", carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12"), base.anexos)
    grupo = jsons_de(rodada.site)["dados/pdm/500.json"]["codigos"][0]["unidades"][0]
    assert grupo["resumo"]["precos"] == 120 and grupo["valores_atipicos"] == 0
    assert SELO not in htmls_de(rodada.site)["material/500.html"]


# ---------- as medições ----------

@pytest.mark.parametrize("preco", [1.0, 10.0, 50.0])
def test_medicoes_tambem_nao_marcam_precos_iguais(preco):
    registros = [test_prova_de_conceito.registro(numero, precoUnitario=preco) for numero in range(120)]
    contas = m05_precos.descrever(registros)
    assert contas["precos_avaliados_pela_regra"] == 120
    assert contas["valores_atipicos"] == contas["valores_atipicos_com_fator_3"] == 0

    linhas = prova.preparar(registros)
    assert [linha["atipico"] for linha in linhas] == [False] * 120
    pagina = prova.pagina(999999, "ITEM", linhas, "2026-11-13T00:00:00Z")
    assert "<dt>Valores atípicos</dt><dd>0</dd>" in pagina
    assert '<span class="selo">valor atípico' not in pagina and not re.search(r'<rect class="barra atipica"', pagina)
