"""Série do IPCA: contrato, coleta, correção e o que ela muda no site. A API do IBGE é falsa e qualquer conexão é recusada."""
import csv
import gzip
import hashlib
import io
import json
import re
import socket
import traceback
from pathlib import Path

import pytest

from investigacao import coleta, estatistica
from investigacao import m18_ipca as m18
from observatorio import coletar, exportar, fornecedores, gerar, ipca, orgaos, site
from observatorio.retiradas import Retiradas
from tests import ficticio
from tests.ficticio import registro
from tests.test_observatorio_acervo import (A, B, REGISTROS_DE_A, REGISTROS_DE_B, cadastro, carga, dados, linhas_de, publicar, segredos_em)
from tests.test_observatorio_coletar import Fonte, rodar
from tests.test_observatorio_orgaos import ORGAO, compras, pares_de
from tests.test_observatorio_site import FIM_DA_CELULA, FIM_DA_LINHA, Leitor

RAIZ = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


# ---------- série fictícia ----------

def indices_ate(ultimo: str = "2026-11", primeiro: str = "1993-12") -> dict[str, float]:
    """Dezembro de 1993 vale 100, e cada mês soma 1. Junho de 2026 é 490; novembro, 495."""
    return {mes: 100.0 + i for i, mes in enumerate(m18.meses_entre(primeiro, ultimo))}


def resposta_do_ibge(indices: dict[str, float] | None = None, **mudancas) -> bytes:
    """O corpo que a API devolve, com um campo trocado se for o caso."""
    indices = indices_ate() if indices is None else indices
    serie = {mes.replace("-", ""): valor if isinstance(valor, str) else f"{valor:.13f}" for mes, valor in indices.items()}
    localidade = {"id": "1", "nivel": {"id": "N1", "nome": "Brasil"}, "nome": "Brasil"}
    do_brasil = {"localidade": localidade, "serie": serie, **mudancas.pop("no_brasil", {})}
    resultado = {"classificacoes": [], "series": [do_brasil], **mudancas.pop("no_resultado", {})}
    variavel = {"id": "2266", "variavel": "IPCA - Número-índice (base: dezembro de 1993 = 100)", "unidade": "Número-índice",
                "resultados": [resultado], **mudancas}
    return json.dumps([variavel], ensure_ascii=False).encode()


class Ibge:
    """A API em memória. `status` são as respostas ruins que vêm antes da boa."""

    def __init__(self, corpo: bytes | None = None, status=()):
        self.corpo, self.status, self.pedidos = resposta_do_ibge() if corpo is None else corpo, list(status), []

    def __call__(self, url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        self.pedidos.append((metodo, url, cabecalhos))
        status = self.status.pop(0) if self.status else 200
        return status, {"Content-Type": "application/json"}, self.corpo if status == 200 else b""


@pytest.fixture
def ibge(monkeypatch) -> Ibge:
    fonte = Ibge()
    monkeypatch.setattr(coletar, "transporte_urllib", lambda *a, **k: fonte(*a, **k))
    monkeypatch.setattr(coletar.time, "sleep", lambda segundos: None)
    return fonte


def serie(ultimo: str = "2026-11", referencia: str | None = None) -> ipca.Serie:
    return ipca.montar(indices_ate(ultimo), referencia, {"fonte": ipca.FONTE, "coletado_em": "2026-12-24T17:57:58Z", "sha256": "0" * 64})


# ---------- contrato ----------

def test_resposta_da_api_vira_mes_e_numero():
    lida = ipca.ler_resposta(resposta_do_ibge())
    assert (len(lida), lida["1993-12"], lida["2026-06"], lida["2026-11"]) == (396, 100.0, 490.0, 495.0)
    assert list(lida) == sorted(lida)


def test_resposta_comprimida_sem_pedir_tambem_e_lida():
    assert ipca.ler_resposta(gzip.compress(resposta_do_ibge())) == ipca.ler_resposta(resposta_do_ibge())


def mudada(**meses) -> dict:
    """A série com o índice de alguns meses trocado; None tira o mês. `m2020_05` é maio de 2020."""
    feita = indices_ate()
    for nome, valor in meses.items():
        mes = nome[1:].replace("_", "-")
        feita.pop(mes) if valor is None else feita.update({mes: valor})
    return feita


def _fora_de_ordem() -> dict:
    feita = indices_ate()
    maio = feita.pop("2020-05")
    return {**feita, "2020-05": maio}


SERIES_RUINS = {
    "vazia": ({}, "nenhum mês"), "buraco": (mudada(m2020_05=None), "falta o mês 2020-05"),
    "buraco-na-virada": (mudada(m2019_12=None), "falta o mês 2019-12"), "fora-de-ordem": (_fora_de_ordem(), "falta o mês 2020-05"),
    "ao-contrario": (dict(reversed(indices_ate().items())), "2026-10 vem depois de 2026-11: os meses estão fora de ordem"),
    "zero": (mudada(m2020_05=0.0), "2020-05 não é um número maior que zero"), "negativo": (mudada(m2020_05=-1.0), "2020-05"),
    "digito-perdido": (mudada(m2020_05=41.7), "2020-05 não é plausível"), "digito-a-mais": (mudada(m2020_05=4170.0), "2020-05 não é plausível"),
    "outra-base": (mudada(m1993_12=101.0), "1993-12 não é 100")}


@pytest.mark.parametrize("indices,motivo", SERIES_RUINS.values(), ids=SERIES_RUINS.keys())
def test_serie_fora_do_contrato_e_recusada_na_resposta_e_no_arquivo(tmp_path, indices, motivo):
    with pytest.raises(ipca.IpcaInvalido, match=motivo):
        ipca.ler_resposta(resposta_do_ibge(indices))
    with pytest.raises(ipca.IpcaInvalido, match=motivo):
        ipca.carregar(arquivo(tmp_path, indices=indices))


@pytest.mark.parametrize("valor", [float("nan"), float("inf"), True, "417.0", None])
def test_indice_que_nao_e_numero_finito_e_recusado(tmp_path, valor):
    with pytest.raises(ipca.IpcaInvalido, match="2020-05"):
        ipca.carregar(arquivo(tmp_path, indices={**indices_ate(), "2020-05": valor}))


@pytest.mark.parametrize("mes", ["2026-13", "2026-00", "2026-1", "202612", "2026-12-01", "dez/2026", "", "２０２６-12"])
def test_mes_fora_do_formato_e_recusado(tmp_path, mes):
    with pytest.raises(ipca.IpcaInvalido, match="fora do formato"):
        ipca.carregar(arquivo(tmp_path, indices={**indices_ate(), mes: 496.0}))


def test_mes_repetido_e_recusado_nos_dois(tmp_path):
    repetida = resposta_do_ibge().replace(b'"202611":', b'"202610":')
    with pytest.raises(ipca.IpcaInvalido):
        ipca.ler_resposta(repetida)
    caminho = arquivo(tmp_path)
    caminho.write_text(caminho.read_text(encoding="utf-8").replace('"2026-11":', '"2026-10":'), encoding="utf-8")
    with pytest.raises(ipca.IpcaInvalido, match="JSON válido"):
        ipca.carregar(caminho)


CORPO = resposta_do_ibge()
RESPOSTAS_RUINS = {
    "nada": b"", "html": b"<html>Service Unavailable</html>", "lista-vazia": b"[]", "objeto": b"{}", "truncada": CORPO[:len(CORPO) // 2],
    "comprimida-truncada": gzip.compress(CORPO)[:-20], "comprimida-sem-a-conferencia-do-fim": gzip.compress(CORPO)[:-4],
    "gzip-quebrado": gzip.compress(CORPO)[:5] + b"xxxx",
    "duas-variaveis": b"[" + CORPO[1:-1] + b"," + CORPO[1:-1] + b"]",
    "outra-variavel": resposta_do_ibge(id="63"), "outra-base-no-nome": resposta_do_ibge(variavel="IPCA (base: dezembro de 2020 = 100)"),
    "sem-resultado": resposta_do_ibge(resultados=[]), "com-classificacao": resposta_do_ibge(no_resultado={"classificacoes": [{"id": "315"}]}),
    "outro-lugar": resposta_do_ibge(no_brasil={"localidade": {"id": "2", "nivel": {"id": "N1"}}}),
    "outro-nivel": resposta_do_ibge(no_brasil={"localidade": {"id": "1", "nivel": {"id": "N2"}}}),
    "serie-em-lista": resposta_do_ibge(no_brasil={"serie": []}), "sem-valor": resposta_do_ibge({**indices_ate(), "2026-12": "..."}),
    "periodo-que-nao-e-mes": resposta_do_ibge({**indices_ate(), "2026-13": 496.0}), "sem-a-base": resposta_do_ibge(indices_ate(primeiro="2020-01")),
    "bomba": gzip.compress(b" " * (ipca.TAMANHO_MAXIMO + 10))}


@pytest.mark.parametrize("corpo", RESPOSTAS_RUINS.values(), ids=RESPOSTAS_RUINS.keys())
def test_resposta_fora_do_esquema_e_recusada_sem_rastro_do_conteudo(corpo):
    with pytest.raises(ipca.IpcaInvalido, match="Série do IPCA recusada") as erro:
        ipca.ler_resposta(corpo)
    assert len(str(erro.value)) < 200 and "Service" not in "".join(traceback.format_exception(erro.value)).split("IpcaInvalido")[-1]


def arquivo(pasta: Path, **mudancas) -> Path:
    conteudo = {"versao": 1, "fonte": ipca.FONTE, "endereco": ipca.ENDERECO, "agregado": 1737, "variavel": 2266, "base": ipca.BASE,
                "coletado_em": "2026-12-24T17:57:58Z", "sha256": "a" * 64, "indices": indices_ate(), **mudancas}
    caminho = pasta / "ipca.json"
    caminho.write_text(json.dumps({campo: valor for campo, valor in conteudo.items() if valor is not ...}), encoding="utf-8")
    return caminho


@pytest.mark.parametrize("mudanca", [
    {"versao": 2}, {"versao": True}, {"versao": 1.0}, {"fonte": "outra"}, {"endereco": "https://exemplo.com/ipca"}, {"variavel": 63}, {"agregado": 7060}, {"base": "2020 = 100"},
    {"coletado_em": "ontem"}, {"coletado_em": None}, {"sha256": "abc"}, {"sha256": ...}, {"extra": 1}, {"indices": ...}])
def test_arquivo_sem_a_procedencia_certa_e_recusado(tmp_path, mudanca):
    with pytest.raises(ipca.IpcaInvalido, match="procedência"):
        ipca.carregar(arquivo(tmp_path, **mudanca))


@pytest.mark.parametrize("conteudo", [None, "", "{", "[]", "null", '{"indices": {}}'])
def test_arquivo_que_nao_e_uma_serie_e_recusado(tmp_path, conteudo):
    caminho = tmp_path / "ipca.json"
    if conteudo is not None:
        caminho.write_text(conteudo, encoding="utf-8")
    with pytest.raises(ipca.IpcaInvalido):
        ipca.carregar(caminho)


def test_arquivo_cortado_no_comeco_e_recusado(tmp_path):
    """Sem dezembro de 1993 não dá para conferir a base, no arquivo como na resposta."""
    with pytest.raises(ipca.IpcaInvalido, match="falta 1993-12, o mês da base"):
        ipca.carregar(arquivo(tmp_path, indices=indices_ate(primeiro="2020-01")))


def test_contrato_acompanha_a_medicao_da_fonte():
    """O endereço é o que a medição 18 leu, e os limites do salto contêm todos os que ela achou."""
    medida = json.loads((RAIZ / "investigacao/resultados/m18_ipca.json").read_text(encoding="utf-8"))
    assert medida["endereco"] == ipca.ENDERECO and medida["continua"] is True and medida["valores_que_nao_sao_numero"] == 0
    assert ipca.SALTOS[0] < medida["menor_salto"]["razao"] < medida["maior_salto"]["razao"] < ipca.SALTOS[1]
    assert float(medida["indice_da_base"]) == 100 and ipca.BASE in medida["variavel"]["nome"]
    assert all(ano["calculada"] == ano["anunciada"] for ano in medida["inflacao_do_ano"].values())
    assert ipca.DOMINIO in coleta.carregar_catalogo()["fontes"]


# ---------- coleta ----------

def test_baixar_faz_um_pedido_e_grava_a_procedencia(tmp_path, ibge, capsys):
    saida = tmp_path / "ipca.json"
    assert ipca.main(["baixar", "--saida", str(saida)]) == 0
    assert json.loads(capsys.readouterr().out) == {"meses": 396, "primeiro_mes": "1993-12", "ultimo_mes": "2026-11",
                                                   "coletado_em": json.loads(saida.read_text(encoding="utf-8"))["coletado_em"]}
    (metodo, url, cabecalhos), = ibge.pedidos
    assert (metodo, url) == ("GET", ipca.ENDERECO) and "@" not in str(cabecalhos) and cabecalhos["User-Agent"] == coleta.USER_AGENT
    gravado = json.loads(saida.read_text(encoding="utf-8"))
    assert gravado["sha256"] == hashlib.sha256(ibge.corpo).hexdigest() and gravado["indices"] == indices_ate()
    assert ipca.carregar(saida).referencia == "2026-11"
    # A conta de pedidos é desta execução: nada vai para a da investigação.
    assert json.loads((tmp_path / "ipca/execucoes/0001/_orcamento" / f"{ipca.DOMINIO}.json").read_text(encoding="utf-8"))["requisicoes"] == 1


def test_o_hash_e_o_da_resposta_como_chegou(tmp_path, ibge):
    ibge.corpo = gzip.compress(resposta_do_ibge())
    ipca.baixar(tmp_path / "ipca.json")
    assert json.loads((tmp_path / "ipca.json").read_text(encoding="utf-8"))["sha256"] == hashlib.sha256(ibge.corpo).hexdigest()


@pytest.mark.parametrize("status,codigo", [([500] * 3, coletar.SAIDA_RETOMAVEL), ([0] * 3, coletar.SAIDA_RETOMAVEL), ([404], coletar.SAIDA_RETOMAVEL),
                                           ([403] * 3, coletar.SAIDA_ERRO)])
def test_fonte_que_falha_nao_troca_a_serie_que_ja_existe(tmp_path, ibge, capsys, status, codigo):
    saida = arquivo(tmp_path)
    antes, ibge.status = saida.read_bytes(), list(status)
    assert ipca.main(["baixar", "--saida", str(saida)]) == codigo
    assert saida.read_bytes() == antes and capsys.readouterr().err and len(ibge.pedidos) == len(status)
    if codigo == coletar.SAIDA_ERRO:  # bloqueio: a execução seguinte só pede se alguém disser que pode
        assert ipca.main(["baixar", "--saida", str(saida)]) == coletar.SAIDA_ERRO and "--depois-de-bloqueio" in capsys.readouterr().err
        assert ipca.main(["baixar", "--saida", str(saida), "--depois-de-bloqueio"]) == 0


def test_falha_na_gravacao_preserva_a_serie_e_nao_deixa_sobra(tmp_path, ibge, monkeypatch):
    saida, trocar = arquivo(tmp_path), Path.replace
    antes = saida.read_bytes()

    def falhar(origem, destino):
        if Path(destino) == saida.resolve():
            raise PermissionError("arquivo em uso")
        return trocar(origem, destino)
    monkeypatch.setattr(Path, "replace", falhar)
    with pytest.raises(PermissionError, match="em uso"):
        ipca.baixar(saida)
    assert saida.read_bytes() == antes and not list(tmp_path.rglob("*.tmp"))


@pytest.mark.parametrize("teto", [0, -1,coleta.carregar_catalogo()["fontes"][ipca.DOMINIO]["teto"] + 1])
def test_teto_fora_da_faixa_e_recusado_antes_da_rede(tmp_path, ibge, capsys, teto):
    assert ipca.main(["baixar", "--saida", str(tmp_path / "ipca.json"), "--teto", str(teto)]) == coletar.SAIDA_ERRO
    assert "teto de requisições" in capsys.readouterr().err and ibge.pedidos == []


def test_teto_da_execucao_limita_as_novas_tentativas(tmp_path, ibge, capsys):
    ibge.status = [500] * 3
    assert ipca.main(["baixar", "--saida", str(tmp_path / "ipca.json"), "--teto", "2"]) == coletar.SAIDA_RETOMAVEL
    assert "teto de 2" in capsys.readouterr().err and len(ibge.pedidos) == 2


def test_serie_ruim_nao_e_gravada(tmp_path, ibge, capsys):
    ibge.corpo = resposta_do_ibge(mudada(m2020_05=None))
    assert ipca.main(["baixar", "--saida", str(tmp_path / "ipca.json")]) == coletar.SAIDA_ERRO
    assert "falta o mês 2020-05" in capsys.readouterr().err and not (tmp_path / "ipca.json").exists()


@pytest.mark.parametrize("onde", ["ipca.json", "build/ipca.json", "observatorio/ipca.json", "docs/ipca.json", "dados/ipca.txt", "dados/../ipca.json"])
def test_dentro_do_repositorio_a_serie_so_vai_para_dados(ibge, capsys, onde):
    assert ipca.main(["baixar", "--saida", str(RAIZ / onde)]) == coletar.SAIDA_ERRO
    assert "dados/" in capsys.readouterr().err and ibge.pedidos == [] and not (RAIZ / onde).exists()


# ---------- correção ----------

@pytest.mark.parametrize("data,preco,esperado", [
    ("2026-06-15", 49.0, 49.0 * 495 / 490), ("2025-07-01", 10.0, 10.0 * 495 / 479), ("1994-01-31", 1.0, 495 / 101),
    ("2026-11-30", 7.77, 7.77),              # o mês de referência: fator 1, sem mexer no preço
    ("2026-12-01", 10.0, None),              # posterior ao último IPCA: nada é estimado
    ("2027-01-15", 10.0, None), (None, 10.0, None), ("2026-06-15", None, None), ("1993-11-30", 10.0, None)])
def test_correcao_e_a_razao_dos_dois_indices(data, preco, esperado):
    corrigido = serie().corrigir(preco, data)
    assert corrigido == (None if esperado is None else pytest.approx(esperado, rel=1e-12))


def test_correcao_com_numeros_oficiais():
    """De dezembro de 2020 a dezembro de 2021 a inflação anunciada pelo IBGE foi de 10,06%. Os índices são os da fonte."""
    oficiais = (5560.59, 5574.49, 5622.43, 5674.72, 5692.31, 5739.56, 5769.98, 5825.37, 5876.05, 5944.21, 6018.51, 6075.69, 6120.04)
    feita = ipca.montar(dict(zip(m18.meses_entre("2020-12", "2021-12"), oficiais)))
    assert feita.corrigir(100.0, "2020-12-10") == pytest.approx(110.06, abs=0.005)
    assert feita.corrigir(100.0, "2021-11-10") == pytest.approx(100.73, abs=0.005)  # 0,73% em dezembro de 2021


def test_outro_mes_de_referencia():
    feita = serie(referencia="2026-06")
    assert feita.corrigir(10.0, "2025-07-01") == pytest.approx(10.0 * 490 / 479) and feita.corrigir(10.0, "2026-06-30") == 10.0
    assert feita.corrigir(10.0, "2026-07-01") is None  # depois da referência, mesmo com índice na série
    with pytest.raises(ipca.IpcaInvalido, match="referência"):
        serie(referencia="2026-12")


def test_contagem_separa_os_motivos():
    assert serie().contar(["2026-06-01", "2026-12-01", "2027-01-01", None, "1990-01-01"]) == {
        "corrigidos": 1, "sem_correcao": {"depois_do_ultimo_ipca": 2, "sem_data": 1, "antes_da_serie": 1}}


# ---------- no site ----------

DEPOIS = [registro(901, dataCompra="2026-12-05"), registro(902, dataCompra="2026-12-06"), registro(903, dataCompra=None)]


def gerado(pasta: Path, da_coleta, do_mes=None, com=None, anterior=None, pedidos=Retiradas()):
    medidas = gerar.gerar(da_coleta, do_mes or cadastro(), pasta, anterior=anterior, pedidos=pedidos, serie=com)
    return pasta, medidas


def ler(pasta: Path, nome: str) -> dict:
    return json.loads((pasta / "dados" / nome).read_text(encoding="utf-8"))


def pagina(pasta: Path, nome: str) -> str:
    return (pasta / nome).read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def com_ipca(tmp_path_factory) -> Path:
    return gerado(tmp_path_factory.mktemp("com") / "site", carga([*REGISTROS_DE_A, *DEPOIS, *REGISTROS_DE_B], A, B), com=serie())[0]


@pytest.fixture(scope="module")
def sem_ipca(tmp_path_factory) -> Path:
    return gerado(tmp_path_factory.mktemp("sem") / "site", carga([*REGISTROS_DE_A, *DEPOIS, *REGISTROS_DE_B], A, B))[0]


def test_sem_a_serie_o_site_nao_fala_de_ipca(sem_ipca):
    assert not (sem_ipca / "dados/ipca.json").exists() and "ipca" not in ler(sem_ipca, "manifesto.json")
    for caminho in sem_ipca.rglob("*"):
        if caminho.suffix in (".html", ".json", ".csv"):
            texto = caminho.read_text(encoding="utf-8").replace("corrigidos_pelo_ipca", "")
            assert "ipca" not in texto.lower(), caminho.name
    assert ler(sem_ipca, "orgao/070014.json")["valores"] == {"corrigidos_pelo_ipca": False, "referencia": None}
    assert "sem correção pela inflação" in pagina(sem_ipca, "orgao/070014.html") and "sem correção pela inflação" in pagina(sem_ipca, "metodologia.html")


def test_a_serie_nao_muda_parquet_conciliacao_nem_indices(com_ipca, sem_ipca):
    com, sem = dados(com_ipca), dados(sem_ipca)
    assert set(com) - set(sem) == {"dados/ipca.json"}
    iguais = {nome for nome in sem if com[nome] == sem[nome]}
    assert {nome for nome in sem if nome.endswith(".parquet")} | {"dados/conciliacao.json", "dados/indice.json", "dados/qualidade.json"} <= iguais
    assert ler(com_ipca, "conciliacao.json")["fechou"] is True
    da_epoca = [ler(pasta, "pdm/500.json")["codigos"][0]["unidades"][0] for pasta in (com_ipca, sem_ipca)]
    com_corrigido = da_epoca[0].pop("corrigido")
    assert da_epoca[0] == da_epoca[1] and com_corrigido["resumo"]


def test_resumo_corrigido_refeito_a_mao(com_ipca):
    material = ler(com_ipca, "pdm/500.json")
    grupo = material["codigos"][0]["unidades"][0]
    usados = [linha for linha in linhas_de(com_ipca).values() if linha["pdm"] == "500" and linha["criterio"] == "preço unitário" and linha["preco"]]
    esperados = sorted(linha["preco"] * 495 / (490 - (6 - linha["data"].month) - 12 * (2026 - linha["data"].year))
                       for linha in usados if linha["data"] and linha["data"].isoformat() < "2026-12")
    # Três compras de mês posterior ou sem data, e a 57 da carga, que também não tem data.
    assert (len(usados), len(esperados)) == (57, 53)
    corrigido = grupo["corrigido"]
    assert corrigido["resumo"]["precos"] == 53 and corrigido["resumo"]["mediana"] == pytest.approx(estatistica.quantil(esperados, 0.5), abs=1e-6)
    assert (corrigido["resumo"]["minimo"], corrigido["resumo"]["maximo"]) == pytest.approx((esperados[0], esperados[-1]), abs=1e-6)
    assert corrigido["sem_correcao"] == {"depois_do_ultimo_ipca": 2, "sem_data": 2, "antes_da_serie": 0}
    assert material["ipca"] == {"referencia": "2026-11", "precos_corrigidos": 53, "sem_correcao": corrigido["sem_correcao"]}
    # O mês inteiro tem o mesmo fator, e o mês posterior ao IPCA fica fora da série corrigida.
    da_epoca, por_mes = {m["mes"]: m for m in grupo["por_mes"]}, {m["mes"]: m for m in corrigido["por_mes"]}
    assert set(da_epoca) - set(por_mes) == {"2026-12"}
    assert por_mes["2026-01"]["mediana"] == pytest.approx(da_epoca["2026-01"]["mediana"] * 495 / 485, abs=1e-5)


def test_pagina_do_material_mostra_os_dois_valores_e_o_que_ficou_de_fora(com_ipca):
    texto = " ".join(pagina(com_ipca, "material/500.html").split())
    assert "Preços corrigidos pelo IPCA para <strong>11/2026</strong>, ao lado dos valores da época" in texto
    assert ("De 57 preços usados nas contas, 53 têm correção. Os outros continuam só com o valor da época: 2 de mês posterior ao último IPCA "
            "divulgado e 2 sem data da compra.") in texto
    assert re.search(r'<th scope="col" class="num">Mediana corrigida \(11/2026\)' + FIM_DA_CELULA, texto)
    assert "<h4>Corrigidos pelo IPCA para 11/2026</h4>" in texto and "<dt>Mediana da época</dt>" in texto and "<dt>Mediana corrigida</dt>" in texto
    corrigida = ler(com_ipca, "pdm/500.json")["codigos"][0]["unidades"][0]["corrigido"]["resumo"]["mediana"]
    assert f"<dt>Mediana corrigida</dt><dd>{site.preco(corrigida)}</dd>" in texto


def test_grafico_mensal_tem_as_duas_linhas_a_legenda_e_a_tabela(com_ipca):
    texto = pagina(com_ipca, "material/500.html")
    evolucao = texto[texto.index("<h4>Evolução</h4>"):texto.index("<h4>Quem fornece</h4>")]
    assert re.findall(r'<polyline class="([^"]*)"', evolucao) == ["linha epoca", "linha"]
    assert '<p class="legenda"><span>corrigida pelo IPCA para 11/2026</span><span class="epoca">valor da época</span></p>' in evolucao
    assert "corrigida pelo IPCA para 11/2026</title>" in evolucao and "A linha cinza é a mediana em valores da época" in evolucao
    cabecalho = re.findall(r'<th scope="col"[^>]*>(.*?)' + FIM_DA_CELULA, evolucao)
    assert cabecalho == ["Mês", "Preços", "1º quartil", "Mediana", "3º quartil", "1º quartil corrigido", "Mediana corrigida", "3º quartil corrigido"]
    dezembro, = re.findall(r'<tr><th scope="row">12/2026(<td.*?)' + FIM_DA_LINHA, evolucao)
    assert dezembro.count("sem correção") == 3


@pytest.mark.parametrize("ultimo,com_mes", [("2026-11", True), ("2026-12", False)])
def test_rotulo_do_fim_diz_o_mes_quando_a_linha_corrigida_acaba_antes(tmp_path, ultimo, com_mes):
    """No começo do mês, a linha da época vai um mês além da corrigida, e o valor ao lado parecia ser o do mês mais novo."""
    registros = [registro(100 * mes + i, dataCompra=f"2026-{mes:02d}-10") for mes in (9, 10, 11, 12) for i in range(6)]
    pasta, _ = gerado(tmp_path / "s", carga(registros, A), com=serie(ultimo))
    texto = pagina(pasta, "material/500.html")
    evolucao = texto[texto.index("<h4>Evolução</h4>"):texto.index("<h4>Quem fornece</h4>")]
    assert ('>em 11/2026</text>' in evolucao) is com_mes and evolucao.count('class="forte"') == 1


def test_rotulo_com_o_mes_nao_encosta_no_eixo(tmp_path):
    """Com o preço em queda, o último valor fica perto do eixo, e a linha dele riscava o mês escrito embaixo do valor."""
    precos_do_mes = {9: 60.0, 10: 50.0, 11: 30.0, 12: 29.9}
    registros = [registro(100 * mes + i, dataCompra=f"2026-{mes:02d}-10", precoUnitario=valor)
                 for mes, valor in precos_do_mes.items() for i in range(6)]
    pasta, _ = gerado(tmp_path / "s", carga(registros, A), com=serie())
    texto = pagina(pasta, "material/500.html")
    evolucao = texto[texto.index("<h4>Evolução</h4>"):texto.index("<h4>Quem fornece</h4>")]
    valor, mes = (float(re.search(rf'y="([0-9.]+)">{escrito}</text>', evolucao).group(1)) for escrito in ("R\\$ 30,00", "em 11/2026"))
    assert mes - valor == pytest.approx(14) and mes <= site.BASE - 4


def test_poucos_meses_corrigidos_deixam_o_grafico_na_epoca(tmp_path):
    """Só dois meses têm correção: a linha é a da época, sem legenda, e a tabela traz as duas."""
    registros = [registro(100 * mes + i, dataCompra=f"2026-{mes:02d}-10") for mes in (10, 11, 12) for i in range(6)]
    pasta, _ = gerado(tmp_path / "s", carga(registros, A), com=serie())
    texto = pagina(pasta, "material/500.html")
    evolucao = texto[texto.index("<h4>Evolução</h4>"):texto.index("<h4>Quem fornece</h4>")]
    assert re.findall(r'<polyline class="([^"]*)"', evolucao) == ["linha"] and "legenda" not in evolucao
    assert "Valores da época, sem correção pela inflação" in evolucao and "Mediana corrigida" in evolucao


@pytest.mark.parametrize("registros,trecho", [
    ([registro(i, dataCompra="2026-12-10") for i in (1, 2)], "Nenhum preço tem correção: 2 de mês posterior ao último IPCA divulgado"),
    ([registro(1, criterioJulgamento="D")], "sem preço comparável"),
    ([registro(1)], "O único preço usado nas contas tem correção")])
def test_paginas_de_grupos_pequenos(tmp_path, registros, trecho):
    pasta, medidas = gerado(tmp_path / "s", carga(registros, A), com=serie())
    texto = pagina(pasta, "material/500.html")
    Leitor(texto)
    assert trecho in texto and medidas["conciliacao"]["fechou"] is True


def test_csv_ganha_duas_colunas_e_guarda_o_preco_da_compra(com_ipca, sem_ipca):
    def lidas(pasta):
        return {linha["registro"]: linha for linha in csv.DictReader(io.StringIO((pasta / "dados/csv/500.csv").read_text(encoding="utf-8-sig"),
                                                                                 newline=""), delimiter=";")}
    com, sem = lidas(com_ipca), lidas(sem_ipca)
    assert list(com["1"])[-2:] == ["preco_corrigido_ipca", "ipca_referencia"] and list(sem["1"]) == list(exportar.COLUNAS_DO_CSV)
    assert all({campo: linha[campo] for campo in sem[chave]} == sem[chave] for chave, linha in com.items())
    assert (com["1"]["data"], com["1"]["preco_unitario"], com["1"]["ipca_referencia"]) == ("2026-02-15", "11", "2026-11")
    assert float(com["1"]["preco_corrigido_ipca"].replace(",", ".")) == pytest.approx(11 * 495 / 486, abs=1e-6)
    for chave in ("901", "903"):
        assert (com[chave]["preco_unitario"] != "", com[chave]["preco_corrigido_ipca"], com[chave]["ipca_referencia"]) == (True, "", "")


def test_csv_so_corrige_o_que_entra_nas_contas(tmp_path):
    """No maior desconto, o campo de preço pode nem ser um preço. Corrigir um percentual pela inflação inventaria um número."""
    fora = [{"criterioJulgamento": "D"}, {"criterioJulgamento": "V", "percentualMaiorDesconto": 5.0}, {"criterioJulgamento": "0"},
            {"precoUnitario": 0.0}, {"precoUnitario": None}]
    registros = [registro(1), *(registro(i, **campos) for i, campos in enumerate(fora, 2)), registro(9, precoUnitario=1200.0, quantidade=1.0)]
    pasta, _ = gerado(tmp_path / "s", carga(registros, A), com=serie())
    linhas = csv.DictReader(io.StringIO((pasta / "dados/csv/500.csv").read_text(encoding="utf-8-sig"), newline=""), delimiter=";")
    com_correcao = {linha["registro"] for linha in linhas if linha["preco_corrigido_ipca"] or linha["ipca_referencia"]}
    assert com_correcao == {"1", "9"}


def test_serie_publicada_e_a_usada_e_esta_no_manifesto(com_ipca):
    publicada = ler(com_ipca, "ipca.json")
    assert publicada["indices"] == indices_ate() and publicada["referencia"] == "2026-11" and publicada["fonte"] == ipca.FONTE
    manifesto = ler(com_ipca, "manifesto.json")
    do_arquivo, = [a for a in manifesto["arquivos"] if a["arquivo"] == "dados/ipca.json"]
    assert do_arquivo["sha256"] == exportar.sha256(com_ipca / "dados/ipca.json")
    # 53 do material 500 e os oito da classe B; quatro sem correção.
    assert manifesto["ipca"] == {"referencia": "2026-11", "precos_corrigidos": 61, "coletado_em": "2026-12-24T17:57:58Z",
                                 "sem_correcao": {"depois_do_ultimo_ipca": 2, "sem_data": 2, "antes_da_serie": 0}}
    assert "dados/ipca.json" in pagina(com_ipca, "dados.html")


def test_metodologia_explica_a_formula_a_fonte_e_a_defasagem(com_ipca):
    texto = pagina(com_ipca, "metodologia.html")
    secao = " ".join(texto[texto.index('id="ipca"'):texto.index('id="valor-atipico"')].split())
    for trecho in ("tabela 1737, variável 2266, base dezembro de 1993 = 100", "(índice de 11/2026 ÷ índice do mês da compra)",
                   "O preço da compra não muda", "no começo do mês seguinte", "nenhuma inflação é estimada",
                   "61 preços foram corrigidos e 4 não: 2 de mês posterior ao último IPCA divulgado e 2 sem data da compra",
                   "não o preço de cada material"):
        assert trecho in secao, trecho
    assert "sem correção pela inflação" not in " ".join(texto.split())


def test_paginas_com_ipca_continuam_sem_estilo_nem_script_embutido(com_ipca):
    estilo = (site.ESTATICOS / "estilo.css").read_text(encoding="utf-8")
    for caminho in com_ipca.rglob("*.html"):
        conteudo = caminho.read_text(encoding="utf-8")
        leitor = Leitor(conteudo)
        politica, = [m["content"] for m in leitor.de("meta") if m.get("http-equiv") == "Content-Security-Policy"]
        assert politica.startswith("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self';") and "unsafe" not in politica
        assert "<style" not in conteudo and all(m.get("src") for m in leitor.de("script"))
        assert not [a for _, atributos in leitor.marcas for a in atributos if a == "style" or a.startswith("on")]
        usadas = {classe for _, atributos in leitor.marcas for classe in (atributos.get("class") or "").split()}
        assert not [classe for classe in usadas if not re.search(rf"\.{classe}\b", estilo)]
        for a in leitor.de("a"):
            if not a["href"].startswith("https://"):
                nome, _, parte = a["href"].partition("#")
                alvo = (caminho.parent / nome).resolve() if nome else caminho
                assert alvo.is_file() and (not parte or f'id="{parte}"' in alvo.read_text(encoding="utf-8")), (caminho.name, a["href"])


def test_mesma_serie_da_os_mesmos_bytes(tmp_path, com_ipca):
    outra, _ = gerado(tmp_path / "s", carga([*REGISTROS_DE_B, *DEPOIS, *REGISTROS_DE_A][::-1], A, B), com=serie())
    assert {a.relative_to(outra): a.read_bytes() for a in outra.rglob("*") if a.is_file()} == {
        a.relative_to(com_ipca): a.read_bytes() for a in com_ipca.rglob("*") if a.is_file()}


# ---------- privacidade ----------

def test_nada_de_fornecedor_mascarado_com_a_serie(com_ipca):
    assert segredos_em(com_ipca) == []


@pytest.mark.parametrize("segredo", [ficticio.NOMES_SECRETOS["mei"], ficticio.MEI, ficticio.CPF])
def test_varredura_le_o_arquivo_da_serie(tmp_path, segredo):
    contaminada = ipca.montar(indices_ate(), None, {"fonte": segredo, "coletado_em": "2026-12-24T17:57:58Z"})
    with pytest.raises(exportar.DadoPessoalNaSaida, match="dados/ipca.json") as erro:
        gerado(tmp_path / "site", carga(REGISTROS_DE_A, A), com=contaminada)
    assert segredo not in str(erro.value) and list(tmp_path.iterdir()) == []


# ---------- versão anterior ----------

@pytest.mark.parametrize("da_base", [None, "2026-08"], ids=["base-sem-ipca", "base-com-outro-mes"])
def test_classe_mantida_e_corrigida_de_novo_com_a_serie_da_rodada(tmp_path, da_base):
    """A versão só guarda o preço da época. A correção é refeita inteira, com qualquer mês de referência na base."""
    primeira = gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "s1", serie=serie(da_base) if da_base else None)
    coletar.preparar_release(tmp_path / "s1", tmp_path / "a1", gerar.tratar(carga(REGISTROS_DE_A, A), cadastro()))
    assert primeira["conciliacao"]["fechou"] is True
    anterior = coletar.carregar_base(tmp_path / "a1")
    gerado(tmp_path / "s2", carga(REGISTROS_DE_B, B), com=serie(), anterior=anterior)
    gerado(tmp_path / "d", carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), com=serie())
    for nome in ("dados/pdm/500.json", "dados/pdm/600.json", "dados/csv/500.csv", "dados/ipca.json", "material/500.html", "dados/orgao/070014.json"):
        assert (tmp_path / "s2" / nome).read_bytes() == (tmp_path / "d" / nome).read_bytes(), nome
    assert ler(tmp_path / "s2", "conciliacao.json")["fechou"] is True
    # E a rodada seguinte pode dispensar a série.
    gerado(tmp_path / "s3", carga(REGISTROS_DE_B, B), anterior=anterior)
    assert "ipca" not in ler(tmp_path / "s3", "pdm/500.json")


def test_anexos_da_versao_nao_dependem_da_serie(tmp_path):
    """preparar-release dispensa --ipca: fora o manifesto e as novidades, que dizem se ela foi usada, os anexos são os mesmos."""
    tratados = gerar.tratar(carga(REGISTROS_DE_A, A), cadastro())
    for nome, com in (("com", serie()), ("sem", None)):
        gerado(tmp_path / f"s-{nome}", carga(REGISTROS_DE_A, A), com=com)
        coletar.preparar_release(tmp_path / f"s-{nome}", tmp_path / nome, tratados)
        assert coletar.verificar_release(tmp_path / nome)["registros"] == 58
    com, sem = ({a.name: a.read_bytes() for a in (tmp_path / nome).iterdir()} for nome in ("com", "sem"))
    assert com.keys() == sem.keys() and {nome for nome in com if com[nome] != sem[nome]} == {
        "manifesto.json", "release-manifesto.json", "novidades.json"}
    assert not [nome for nome in com if "ipca" in nome]


# ---------- órgãos ----------

def do_orgao(registros: list[dict], com=None) -> dict:
    from observatorio import precos
    juncao = precos.juntar([registros])["registros"]
    linhas = precos.tratar(juncao)
    fornecedores.aplicar(linhas, juncao, cadastro())
    feito, = orgaos.calcular(linhas, {A: "2026-12-24T01:14:46Z"}, com)[1][ORGAO]["comparacoes"]
    return feito


def test_comparacao_usa_o_preco_corrigido_dos_dois_lados():
    """O órgão paga 30 em junho de 2026, e os pares pagavam 10 e 20 em julho de 2025, quando o índice era 479."""
    registros = compras(ORGAO, 1, [30.0] * 20, dataCompra="2026-06-10") + pares_de(5, dataCompra="2025-07-10")
    nominal, corrigida = do_orgao(registros), do_orgao(registros, serie())
    assert (nominal["mediana"], nominal["pares"]["mediana"], nominal["razao"]) == (30.0, 15.0, 2.0) and "mediana_da_epoca" not in nominal
    assert corrigida["mediana"] == pytest.approx(30 * 495 / 490, abs=1e-6) and corrigida["mediana_da_epoca"] == 30.0
    assert corrigida["pares"]["mediana"] == pytest.approx(15 * 495 / 479, abs=1e-6)
    assert corrigida["pares"]["q1"] == pytest.approx(10 * 495 / 479, abs=1e-6)
    assert corrigida["razao"] == pytest.approx(2 * 479 / 490, abs=1e-4) and corrigida["pares"]["orgaos"] == 5


def test_a_razao_nao_depende_do_mes_de_referencia():
    registros = compras(ORGAO, 1, [30.0] * 20, dataCompra="2026-03-10") + pares_de(5, dataCompra="2025-07-10")
    assert do_orgao(registros, serie())["razao"] == do_orgao(registros, serie(referencia="2026-06"))["razao"]


def test_compra_sem_correcao_fica_fora_da_comparacao_e_e_contada():
    registros = compras(ORGAO, 1, [30.0] * 20) + compras(ORGAO, 50, [900.0] * 3, dataCompra="2026-12-10") + compras(ORGAO, 60, [900.0], dataCompra=None) \
        + pares_de(5) + pares_de(6, (900.0, 900.0), 4000, 300000, dataCompra="2026-12-10")
    feito = do_orgao(registros, serie())
    assert (feito["registros"], feito["precos"], feito["mediana_da_epoca"]) == (24, 20, 30.0)
    assert feito["fora_da_comparacao"] == {"sem_preco_unitario": 0, "unidade_em_duvida": 0, "sem_correcao": 4}
    assert (feito["pares"]["orgaos"], feito["pares"]["precos"]) == (5, 10)  # os seis que só compraram em dezembro não contam
    assert do_orgao(registros)["precos"] == 24  # sem a série, todos entram


def test_orgao_que_so_tem_compra_sem_correcao(tmp_path):
    registros = compras(ORGAO, 1, [30.0] * 20, dataCompra="2026-12-10") + pares_de(5)
    feito = do_orgao(registros, serie())
    assert (feito["precos"], feito["mediana"], feito["mediana_da_epoca"], feito["pares"]) == (0, None, None, None)
    pasta, _ = gerado(tmp_path / "s", carga(registros, A), com=serie())
    texto = " ".join(pagina(pasta, f"orgao/{ORGAO}.html").split())
    assert "Fora da comparação: 20 registros sem correção pelo IPCA, por ser de mês posterior ao último divulgado ou não ter data" in texto
    # O preço é comparável, só não tem correção ainda.
    assert re.search('<td class="num">sem correção pelo IPCA' + FIM_DA_CELULA, texto) and "sem preço comparável" not in texto


def test_orgao_sem_preco_unitario_continua_sem_preco_comparavel(tmp_path):
    registros = compras(ORGAO, 1, [30.0] * 20, criterioJulgamento="D")
    pasta, _ = gerado(tmp_path / "s", carga(registros, A), com=serie())
    assert re.search('<td class="num">sem preço comparável' + FIM_DA_CELULA, pagina(pasta, f"orgao/{ORGAO}.html"))


def test_pagina_do_orgao_diz_que_a_comparacao_e_corrigida(tmp_path):
    registros = compras(ORGAO, 1, [30.0] * 20) + pares_de(5)
    pasta, _ = gerado(tmp_path / "s", carga(registros, A), com=serie())
    valores = {"corrigidos_pelo_ipca": True, "referencia": "2026-11"}
    assert ler(pasta, "orgaos.json")["valores"] == ler(pasta, f"orgao/{ORGAO}.json")["valores"] == valores
    texto = " ".join(pagina(pasta, f"orgao/{ORGAO}.html").split())
    assert 'estão <a href="../metodologia.html#ipca">corrigidos pelo IPCA</a> para <strong>11/2026</strong>' in texto
    assert "<small>R$ 30,00 na época</small><small>20 preços, 15/01/2026 a 15/06/2026</small>" in texto and "sem correção pela inflação" not in texto


# ---------- linha de comando ----------

def test_comandos_com_a_serie_de_ponta_a_ponta(tmp_path, ibge, capsys, monkeypatch):
    ipca.baixar(tmp_path / "ipca.json")
    rodar(tmp_path / "coleta", Fonte(), classes=[A, B])
    da_rodada = ["--coleta", str(tmp_path / "coleta"), "--sem-cadastro"]
    capsys.readouterr()
    assert gerar.main([*da_rodada, "--ipca", str(tmp_path / "ipca.json"), "--saida", str(tmp_path / "site")]) == 0
    medidas = json.loads(capsys.readouterr().out)
    assert medidas["ipca"] == {"referencia": "2026-11", "precos_corrigidos": 56, "sem_correcao": {
        "depois_do_ultimo_ipca": 0, "sem_data": 1, "antes_da_serie": 0}} and medidas["conciliacao"]["fechou"] is True
    preparar = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos"), *da_rodada]
    assert coletar.main(preparar) == 0 and coletar.main(["verificar-release", str(tmp_path / "anexos")]) == 0


def test_serie_invalida_para_a_geracao_antes_de_qualquer_leitura(tmp_path, capsys, monkeypatch):
    for modulo, nome in ((coletar, "carregar_carga"), (gerar, "carga_do_cache")):
        monkeypatch.setattr(modulo, nome, lambda *_: pytest.fail("leu os dados com uma série inválida"))
    for caminho in (tmp_path / "nao-existe.json", arquivo(tmp_path, indices=mudada(m2020_05=None))):
        with pytest.raises(SystemExit) as parada:
            gerar.main(["--sem-cadastro", "--ipca", str(caminho), "--saida", str(tmp_path / "site")])
        assert parada.value.code == 2 and "Série do IPCA recusada" in capsys.readouterr().err
    assert not (tmp_path / "site").exists()
