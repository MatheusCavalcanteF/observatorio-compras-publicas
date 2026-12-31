"""Preços de bomba da ANP no site: resumos em JSON, escolha dos arquivos, comparação por grupo e páginas. Sem rede, com dados fictícios."""
import copy
import hashlib
import json
import re
import socket
from datetime import date
from html.parser import HTMLParser

import pytest

from investigacao.coleta import ErroDeColeta, carregar_catalogo
from investigacao.comum import PASTA_DADOS
from observatorio import coletar, exportar, gerar, precos, referencias as ref, site
from tests import ficticio
from tests.ficticio import registro
from tests.test_observatorio_acervo import cadastro
from tests.test_observatorio_ipca import serie as serie_do_ipca
from tests.test_observatorio_referencias import SHPC, arquivo, coletor, csv_da_anp, linha_da_anp, pagina, posto
from tests.test_observatorio_site import FIM_DA_CELULA

GASOLINA, DIESEL_S10, DIESEL, GLP = 461506, 461548, 477915, 461652


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


# ---------- fábricas ----------

def resumo(mes="2026-11", uf="PA", produto="GASOLINA", mediana=6.0, postos=12, **campos) -> ref.ResumoDaAnp:
    base = ref.ResumoDaAnp(mes, uf, produto, ref.UNIDADE_DO_PRODUTO[produto], mediana, mediana - 0.25, mediana + 0.25, mediana - 1, mediana + 1,
                           postos * 3, postos)
    return base._replace(**campos)


def procedencia(nome="11-gasolina-etanol.csv", quando="2026-12-25T05:00:00Z") -> dict:
    return {"arquivo": nome, "url": f"https://www.gov.br/anp/{nome}", "bytes": 10, "sha256": hashlib.sha256(nome.encode()).hexdigest(),
            "coletado_em": quando}


def serie(*resumos) -> ref.SerieDaAnp:
    """Novembro de 2026 no Pará, com um posto a menos do que o mínimo no Amapá, e outubro."""
    padrao = [resumo(), resumo(uf="AP", postos=ref.MINIMO_DE_POSTOS - 1), resumo("2026-10", mediana=5.0),
              resumo(produto="DIESEL S10", mediana=7.0), resumo(produto="DIESEL", mediana=6.8), resumo(produto="GLP", mediana=120.0)]
    return ref.montar_anp(resumos or padrao, [procedencia()])


def compra(chave: int, codigo=GASOLINA, **campos) -> dict:
    """Um registro de combustível como a fonte o entrega: litro, sem capacidade."""
    return registro(chave, **{"codigoItemCatalogo": codigo, "descricaoItem": "GASOLINA, USO: PARA AUTOMOTIVOS", "codigoPdm": 19737,
                              "nomePdm": "GASOLINA", "codigoClasse": 9130, "nomeClasse": "COMBUSTÍVEIS", "dataCompra": "2026-11-15",
                              "precoUnitario": 6.0, "siglaUnidadeFornecimento": "L", "capacidadeUnidadeFornecimento": 0.0,
                              "siglaUnidadeMedida": None, **campos})


def carga(registros) -> exportar.Carga:
    return exportar.Carga([registros], "2026-12-20T04:06:22Z", "2026-12-20T04:14:12Z")


def comparar(registros, da_anp=None) -> list[dict | None]:
    """O que a exportação calcula para cada grupo de código e unidade."""
    grupos = precos.por_grupo(precos.tratar(precos.juntar([registros])["registros"]))
    return [ref.comparar_grupo(codigo, unidade, [linha for linha in linhas if precos.comparavel(linha)], da_anp or serie())
            for (codigo, unidade), linhas in grupos.items()]


class Anp:
    """A página e os arquivos da ANP, com postos que não podem aparecer em lugar nenhum."""
    SEGREDOS = ("SEGREDO", "44555666", "66000-000")

    def __init__(self):
        self.pedidos, self.status, self.status_do_arquivo, self.preco = [], 200, 200, "6,00"
        semestres = [("1", "2026", "01"), ("2", "2025", "02"), ("1", "2025", "01"), ("2", "2024", "02")]
        ligacoes = [(f"{n}º semestre de {ano}", f"{SHPC}/dsas/{grupo}/{grupo}-{ano}-{fim}.csv")
                    for grupo in ("ca", "glp") for n, ano, fim in semestres]
        self.html = pagina(*ligacoes, *((f"{mes} de 2026", f"{SHPC}/dsan/2026/{numero}-{grupo}.csv")
                                        for mes, numero in (("Julho", "07"), ("Agosto", "08"), ("Junho", "06")) for grupo in ref.GRUPOS))

    def pagina(self, url, *_, **__):
        self.pedidos.append(url)
        assert url == ref.PAGINA_DA_ANP
        return self.status, {}, self.html.encode()

    def em_fluxo(self, url, *_):
        self.pedidos.append(url)
        nome = url.rsplit("/", 1)[-1]
        do_semestre = re.fullmatch(r"(ca|glp)-([0-9]{4})-0([12])\.csv", nome)
        mes = f"{6 * int(do_semestre[3]):02d}/{do_semestre[2]}" if do_semestre else f"{nome[:2]}/2026"
        por_grupo = {"glp": ("GLP",), "diesel": ("DIESEL", "DIESEL S10"), "gasolina": ("GASOLINA", "ETANOL"), "ca-": ("GASOLINA", "DIESEL")}
        produtos = next(produtos for grupo, produtos in por_grupo.items() if grupo in nome)
        unidade = "R$ / 13 kg" if "glp" in nome else "R$ / litro"
        corpo = csv_da_anp([linha_da_anp(produto, dia=f"10/{mes}", posto=posto(n), preco=self.preco, unidade=unidade)
                            for produto in produtos for n in range(6)])
        return self.status_do_arquivo, {"Content-Length": str(len(corpo))}, iter([corpo]), lambda: None

    def segredos_em(self, texto: str) -> list[str]:
        return [segredo for segredo in self.SEGREDOS if segredo in texto]


# ---------- resumos em JSON ----------

def test_ida_e_volta_pelo_arquivo(tmp_path):
    original = serie()
    ref.salvar_anp(original, tmp_path / "nova" / "anp.json")
    lida = ref.carregar_anp(tmp_path / "nova" / "anp.json")
    assert lida == original and lida.conteudo == original.conteudo
    conteudo = json.loads((tmp_path / "nova" / "anp.json").read_text(encoding="utf-8"))
    assert (conteudo["versao_formato"], conteudo["mes_min"], conteudo["mes_max"]) == (1, "2026-10", "2026-11")
    assert conteudo["coletado_em"] == "2026-12-25T05:00:00Z"
    assert conteudo["arquivos"] == [procedencia()] and set(conteudo["resumos"][0]) == set(ref.ResumoDaAnp._fields)
    assert b"\r" not in (tmp_path / "nova" / "anp.json").read_bytes() and [a.name for a in (tmp_path / "nova").iterdir()] == ["anp.json"]


def test_grupo_com_poucos_postos_nao_vai_para_o_arquivo():
    assert {r["uf"] for r in serie().conteudo["resumos"]} == {"PA"} and serie().meses["GASOLINA"] == {"2026-10", "2026-11"}
    with pytest.raises(ref.ReferenciaInvalida, match="postos suficientes"):
        serie(resumo(postos=ref.MINIMO_DE_POSTOS - 1))


def test_a_ordem_nao_muda_o_resumo_criptografico():
    um, outro = [resumo(), resumo(uf="SP")], [resumo(uf="SP"), resumo()]
    assert serie(*um).conteudo["sha256_conteudo"] == serie(*outro).conteudo["sha256_conteudo"] != serie(resumo()).conteudo["sha256_conteudo"]


def refazer(conteudo: dict) -> dict:
    """O resumo criptográfico certo para um conteúdo mexido: só o contrato pode recusar."""
    campos = {campo: valor for campo, valor in conteudo.items() if campo != "sha256_conteudo"}
    texto = json.dumps(campos, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {**campos, "sha256_conteudo": hashlib.sha256(texto.encode()).hexdigest()}


def _no_resumo(**campos):
    return lambda conteudo: conteudo["resumos"][0].update(campos)


def _no_arquivo(**campos):
    return lambda conteudo: conteudo["arquivos"][0].update(campos)


# Continuam dentro do contrato: com o resumo refeito, cada uma é só outro arquivo válido. Sem refazer, são recusadas.
MEXIDAS_NO_VALOR = [_no_resumo(mediana=6.01), _no_resumo(produto="ETANOL"), lambda conteudo: conteudo["resumos"].pop()]
MEXIDAS = [
    _no_resumo(postos=4, coletas=4), _no_resumo(postos=50), _no_resumo(postos=12.0), _no_resumo(postos=True),
    _no_resumo(minimo=0.0), _no_resumo(maximo=10 ** 400),
    _no_resumo(minimo=-1.0), _no_resumo(q1=9.0), _no_resumo(mediana="6"), _no_resumo(mediana=None), _no_resumo(uf="XX"), _no_resumo(uf=["PA"]),
    _no_resumo(produto="QUEROSENE"), _no_resumo(unidade="galão"), _no_resumo(mes="2026-13"), _no_resumo(posto="POSTO SEGREDO"),
    _no_arquivo(url="https://exemplo.org/x.csv"), _no_arquivo(url="javascript:alert(1)"), _no_arquivo(sha256="x"), _no_arquivo(arquivo="../x.csv"),
    _no_arquivo(arquivo="<b>"), _no_arquivo(bytes="10"), _no_arquivo(coletado_em="ontem"), _no_arquivo(revenda="POSTO SEGREDO"),
    lambda conteudo: conteudo.update(versao_formato=2), lambda conteudo: conteudo.update(versao_formato=True),
    lambda conteudo: conteudo.update(fonte="outra"), lambda conteudo: conteudo.update(mes_max="2027-01"),
    lambda conteudo: conteudo.update(minimo_de_postos=1), lambda conteudo: conteudo.update(a_mais=1),
    lambda conteudo: conteudo.pop("arquivos"), lambda conteudo: conteudo.update(resumos=[]), lambda conteudo: conteudo.update(arquivos=[]),
    lambda conteudo: conteudo.update(resumos={}), lambda conteudo: conteudo["resumos"].reverse(),
    lambda conteudo: conteudo["resumos"].append(conteudo["resumos"][-1])]


@pytest.mark.parametrize("mexer,com_resumo_refeito",
                         [*((mexer, False) for mexer in MEXIDAS_NO_VALOR + MEXIDAS), *((mexer, True) for mexer in MEXIDAS)])
def test_arquivo_adulterado_e_recusado(tmp_path, mexer, com_resumo_refeito):
    conteudo = copy.deepcopy(serie().conteudo)
    mexer(conteudo)
    assert json.dumps(conteudo) != json.dumps(serie().conteudo)  # pelo texto: em Python, True é igual a 1
    (tmp_path / "anp.json").write_text(json.dumps(refazer(conteudo) if com_resumo_refeito else conteudo), encoding="utf-8")
    with pytest.raises(ref.ReferenciaInvalida):
        ref.carregar_anp(tmp_path / "anp.json")


@pytest.mark.parametrize("texto", ["", "{", "[]", "null", '{"versao_formato": 1, "versao_formato": 1}', "[" * 100_000])
def test_arquivo_que_nao_e_a_serie(tmp_path, texto):
    (tmp_path / "anp.json").write_text(texto, encoding="utf-8")
    with pytest.raises(ref.ReferenciaInvalida):
        ref.carregar_anp(tmp_path / "anp.json")
    with pytest.raises(ref.ReferenciaInvalida, match="não pôde ser lido"):
        ref.carregar_anp(tmp_path / "nada.json")


@pytest.mark.parametrize("onde", ["anp.json", "docs/anp.json", "observatorio/estaticos/anp.json", "dados/../anp.json"])
def test_nao_grava_em_pasta_versionada(onde, capsys):
    destino = PASTA_DADOS.parent / onde
    with pytest.raises(ValueError, match="dados/"):
        ref.salvar_anp(serie(), destino)
    for comando in ("baixar-anp", "resumir-anp"):
        assert ref.main([comando, "--pasta", str(PASTA_DADOS / "referencias"), "--saida", str(destino)]) == coletar.SAIDA_ERRO
        assert ref.main([comando, "--pasta", str(PASTA_DADOS.parent / "docs"), "--saida", str(PASTA_DADOS / "x.json")]) == coletar.SAIDA_ERRO
    assert capsys.readouterr().err.count("dados/") == 4 and not destino.exists()


def test_so_grava_json(tmp_path):
    with pytest.raises(ValueError, match="json"):
        ref.salvar_anp(serie(), tmp_path / "anp.csv")


# ---------- escolha e download ----------

def test_escolhe_os_semestres_e_os_meses_depois_deles():
    escolhidos = ref.escolher_da_anp(Anp().html, 2)
    assert list(escolhidos) == ["anp/ca-2026-01.csv", "anp/ca-2025-02.csv", "anp/2026-07-gasolina-etanol.csv", "anp/2026-08-gasolina-etanol.csv",
                                "anp/2026-07-diesel-gnv.csv", "anp/2026-08-diesel-gnv.csv", "anp/glp-2026-01.csv", "anp/glp-2025-02.csv",
                                "anp/2026-07-glp.csv", "anp/2026-08-glp.csv"]  # junho já está no semestre
    assert all(endereco.startswith("https://www.gov.br/anp/") for endereco in escolhidos.values())


@pytest.mark.parametrize("semestres", [0, -1, 5])
def test_semestre_que_a_pagina_nao_tem(semestres):
    with pytest.raises(ref.ReferenciaInvalida, match="semestres pedidos"):
        ref.escolher_da_anp(Anp().html, semestres)


@pytest.mark.parametrize("endereco", ["https://exemplo.org/shpc/dsas/ca/ca-2026-01.zip", "//exemplo.org/anp/shpc/dsas/ca/ca-2026-01.zip",
                                      "/outra/pagina/shpc/dsas/ca/ca-2026-01.zip", f"{SHPC}/dsas/ca/..", f"{SHPC}/dsas/ca/x.exe",
                                      f"{SHPC}/dsas/ca/a b.csv"])
def test_ligacao_para_fora_da_pasta_de_arquivos_nao_e_seguida(endereco):
    texto = pagina(("1º semestre de 2026", endereco), ("1º semestre de 2026", f"{SHPC}/dsas/glp/glp-2026-01.csv"))
    with pytest.raises(ref.ReferenciaInvalida):
        ref.escolher_da_anp(texto, 1)


def test_marcacao_no_texto_da_ligacao_nao_confunde():
    texto = pagina(("<b>1º</b> semestre&nbsp;de <i>2026</i>", f"{SHPC}/dsas/ca/ca-2026-01.zip"),
                   ("Julho de 2026<script>x</script>", f"{SHPC}/dsan/2026/07-glp.csv"))
    assert list(ref.semestrais_da_anp(texto, "ca")) == ["2026-1"] and ref.mensais_da_anp(texto) == {}


def baixar(pasta, fonte, teto=40):
    from investigacao.coleta import Coletor
    catalogo = {"intervalo": 0.0, "bloqueios": 3, "fontes": {"www.gov.br": {"nome": "Teste", "teto": teto}}}
    cliente = Coletor(catalogo, pasta / "conta", fonte.pagina, lambda segundos: None, lambda: 0.0, fonte.em_fluxo, guardar_respostas=False)
    return ref.baixar_da_anp(pasta, cliente, 2)


def test_o_que_ja_esta_na_pasta_nao_e_pedido_de_novo(tmp_path):
    fonte = Anp()
    nomes = baixar(tmp_path, fonte)
    assert len(fonte.pedidos) == 11 and sorted(ref.ler_manifesto(tmp_path)) == sorted(nomes)
    (tmp_path / "anp/2026-08-glp.csv").unlink()
    fonte.pedidos.clear()
    assert baixar(tmp_path, fonte) == nomes and len(fonte.pedidos) == 2  # a página e o arquivo que faltava
    feita = ref.resumir_da_anp(tmp_path, nomes)
    assert len(feita.arquivos) == 10 and feita.meses["GLP"] == {"2025-12", "2026-06", "2026-07", "2026-08"}
    ref.salvar_anp(feita, tmp_path / "anp.json")
    assert not fonte.segredos_em((tmp_path / "anp.json").read_text(encoding="utf-8")) and "revenda" not in str(feita.conteudo).lower()


def test_teto_que_nao_basta_para_antes_do_primeiro_arquivo(tmp_path):
    fonte = Anp()
    with pytest.raises(ref.ReferenciaInvalida, match="só cabem 9 pedidos"):
        baixar(tmp_path, fonte, teto=10)
    assert len(fonte.pedidos) == 1 and not (tmp_path / "anp").exists()
    assert len(baixar(tmp_path / "outra", fonte, teto=11)) == 10


@pytest.fixture
def anp_na_linha_de_comando(monkeypatch) -> Anp:
    fonte = Anp()
    monkeypatch.setattr(coletar, "transporte_urllib", fonte.pagina)
    monkeypatch.setattr(coletar, "transporte_em_fluxo_urllib", fonte.em_fluxo)
    monkeypatch.setattr(coletar.time, "sleep", lambda segundos: None)
    return fonte


@pytest.mark.parametrize("teto", [0, -1, carregar_catalogo()["fontes"][ref.DOMINIO]["teto"] + 1])
def test_teto_fora_da_faixa_e_recusado_antes_da_rede(tmp_path, anp_na_linha_de_comando, capsys, teto):
    assert ref.main(["baixar-anp", "--pasta", str(tmp_path), "--saida", str(tmp_path / "anp.json"), "--teto", str(teto)]) == coletar.SAIDA_ERRO
    assert "teto de requisições" in capsys.readouterr().err and anp_na_linha_de_comando.pedidos == []


def test_teto_da_execucao_limita_as_novas_tentativas(tmp_path, anp_na_linha_de_comando, capsys):
    anp_na_linha_de_comando.status = 500
    assert ref.main(["baixar-anp", "--pasta", str(tmp_path), "--saida", str(tmp_path / "anp.json"), "--teto", "2"]) == coletar.SAIDA_RETOMAVEL
    assert "teto de 2" in capsys.readouterr().err and len(anp_na_linha_de_comando.pedidos) == 2


def test_o_padrao_cabe_no_teto_do_catalogo():
    """Pior caso: a página, os semestres dos dois grupos e seis meses de três grupos."""
    assert 1 + 2 * ref.SEMESTRES + 6 * len(ref.GRUPOS) <= carregar_catalogo()["fontes"][ref.DOMINIO]["teto"]


@pytest.mark.parametrize("status", [0, 404, 500])
def test_pagina_fora_do_ar(tmp_path, status):
    fonte = Anp()
    fonte.status = status
    with pytest.raises(ref.FonteNaoEntregou):
        baixar(tmp_path, fonte)
    assert issubclass(ref.FonteNaoEntregou, ErroDeColeta)


def test_resumir_nao_usa_a_rede_e_confere_a_pasta(tmp_path, capsys):
    baixar(tmp_path, Anp())
    saida = tmp_path / "anp.json"
    assert ref.main(["resumir-anp", "--pasta", str(tmp_path), "--saida", str(saida)]) == 0
    assert json.loads(capsys.readouterr().out)["arquivos"] == 10 and ref.carregar_anp(saida).resumos
    assert ref.main(["resumir-anp", "--pasta", str(tmp_path), "--saida", str(saida), "--so", "anp/2026-08-glp.csv"]) == 0
    assert set(ref.carregar_anp(saida).meses) == {"GLP"}
    (tmp_path / "anp/2026-08-glp.csv").write_bytes(b"mexido")
    assert ref.main(["resumir-anp", "--pasta", str(tmp_path), "--saida", str(saida)]) == coletar.SAIDA_ERRO
    assert ref.main(["resumir-anp", "--pasta", str(tmp_path / "vazia"), "--saida", str(saida)]) == coletar.SAIDA_ERRO
    assert set(ref.carregar_anp(saida).meses) == {"GLP"}  # o arquivo de antes continua


MENSAIS_DO_SEGUNDO = [f"anp/2026-{mes:02d}-{grupo}.csv" for mes in range(7, 13) for grupo in ref.GRUPOS]


def pasta_com(pasta, nomes) -> None:
    """Uma pasta em que `baixar-anp` já juntou esses arquivos. O semestre traz uma coleta por mês e produto; o mensal, só as do mês dele."""
    manifesto = {}
    for nome in nomes:
        curto = nome.removeprefix("anp/")
        do_semestre = re.fullmatch(r"(ca|glp)-([0-9]{4})-0([12])\.csv", curto)
        do_mes = re.fullmatch(r"([0-9]{4})-([0-9]{2})-(.+)\.csv", curto)
        if do_semestre:
            ano, fim, grupo = do_semestre[2], 6 * int(do_semestre[3]), do_semestre[1]
            meses = range(fim - 5, fim + 1)
        else:
            ano, meses, grupo = (do_mes[1], [int(do_mes[2])], do_mes[3]) if do_mes else ("2020", [1], "gasolina-etanol")
        produtos = {"ca": ("GASOLINA", "DIESEL"), "gasolina-etanol": ("GASOLINA",), "diesel-gnv": ("DIESEL",), "glp": ("GLP",)}[grupo]
        corpo = csv_da_anp([linha_da_anp(produto, dia=f"10/{mes:02d}/{ano}", posto=posto(n), unidade="R$ / 13 kg" if grupo == "glp" else "R$ / litro")
                            for produto in produtos for mes in meses for n in range(6)])
        (pasta / nome).parent.mkdir(parents=True, exist_ok=True)
        (pasta / nome).write_bytes(corpo)
        manifesto[nome] = {"url": f"https://www.gov.br/{nome}", "bytes": len(corpo), "sha256": hashlib.sha256(corpo).hexdigest(),
                           "coletado_em": "2027-02-10T05:00:00Z"}
    (pasta / ref.MANIFESTO).write_text(json.dumps(manifesto), encoding="utf-8")


def resumir(pasta, *so) -> tuple[int, list[str], dict]:
    saida = pasta / "anp.json"
    codigo = ref.main(["resumir-anp", "--pasta", str(pasta), "--saida", str(saida), *(["--so", *so] if so else [])])
    lida = ref.carregar_anp(saida) if codigo == 0 else None
    return codigo, [arquivo["arquivo"] for arquivo in lida.arquivos] if lida else [], lida.meses if lida else {}


def test_resumir_depois_da_virada_troca_os_meses_pelo_semestre(tmp_path):
    semestrais = ["anp/ca-2026-01.csv", "anp/ca-2026-02.csv", "anp/glp-2026-01.csv", "anp/glp-2026-02.csv"]
    janeiro = [f"anp/2027-01-{grupo}.csv" for grupo in ref.GRUPOS]
    pasta_com(tmp_path, [*MENSAIS_DO_SEGUNDO, *semestrais, *janeiro])
    codigo, arquivos, meses = resumir(tmp_path)
    assert codigo == 0 and arquivos == sorted(nome.removeprefix("anp/") for nome in semestrais + janeiro)
    assert meses["GASOLINA"] == meses["DIESEL"] == meses["GLP"] == {*(f"2026-{mes:02d}" for mes in range(1, 13)), "2027-01"}


def test_resumir_so_troca_os_meses_do_grupo_que_ja_tem_o_semestre(tmp_path):
    """O semestre de automotivos vale para dois grupos de meses; o de GLP pode sair depois, e até lá valem os meses dele."""
    pasta_com(tmp_path, [*MENSAIS_DO_SEGUNDO, "anp/ca-2026-02.csv", "anp/glp-2026-01.csv"])
    codigo, arquivos, meses = resumir(tmp_path)
    assert codigo == 0 and arquivos == [*(f"2026-{mes:02d}-glp.csv" for mes in range(7, 13)), "ca-2026-02.csv", "glp-2026-01.csv"]
    assert len(meses["GLP"]) == 12 and len(meses["GASOLINA"]) == 6


def test_resumir_sem_semestre_na_pasta_usa_todos_os_meses(tmp_path):
    pasta_com(tmp_path, MENSAIS_DO_SEGUNDO)
    assert len(resumir(tmp_path)[1]) == 18


def test_resumir_mantem_arquivo_de_nome_fora_do_padrao(tmp_path):
    outros = ["anp/coletas.csv", "anp/2026-13-glp.csv.zip"]
    pasta_com(tmp_path, [outros[0], "anp/2026-07-glp.csv", "anp/glp-2026-02.csv"])
    assert resumir(tmp_path)[:2] == (0, ["coletas.csv", "glp-2026-02.csv"])
    nomes = dict.fromkeys([*outros, "anp/metadados.pdf", "cmed/lista.csv", "anp/glp-2026-02.zip", "anp/2026-12-glp.csv"], {})
    assert ref.escolher_da_pasta(nomes) == [*outros, "anp/glp-2026-02.zip"]


def test_resumir_com_so_usa_exatamente_os_arquivos_pedidos(tmp_path, capsys):
    """Quem pede o mês e o semestre dele recebe o erro de coleta repetida, e não uma escolha calada."""
    pasta_com(tmp_path, ["anp/2026-07-glp.csv", "anp/glp-2026-02.csv"])
    assert resumir(tmp_path, "anp/2026-07-glp.csv")[:2] == (0, ["2026-07-glp.csv"])
    assert resumir(tmp_path, "anp/2026-07-glp.csv", "anp/glp-2026-02.csv")[0] == coletar.SAIDA_ERRO
    assert "outro arquivo já trouxe esse produto nesse mês" in capsys.readouterr().err


# ---------- unidade ----------

@pytest.mark.parametrize("produto,unidade,serve", [
    ("GASOLINA", "L", True), ("DIESEL", "LITRO", True), ("GASOLINA", "GL 20 L", False), ("GASOLINA", "SEM UNIDADE", False),
    ("GASOLINA", "UN", False), ("DIESEL S10", "M3", False), ("GASOLINA", "BJ 13 KG", False), ("GLP", "BJ 13 KG", True),
    ("GLP", "BOTIJÃO 13,00 KG", True), ("GLP", "13 KG", True), ("GLP", "BJ 45 KG", False), ("GLP", "BJ 113 KG", False),
    ("GLP", "BJ 13.5 KG", False), ("GLP", "BJ 130 KG", False), ("GLP", "BJ KG", False), ("GLP", "KG", False), ("GLP", "BJ", False),
    ("GLP", "BJ 13 L", False), ("GLP", "CJ 2 X 13 KG", False), ("GLP", "SEM UNIDADE", False), ("GLP", "L", False), ("GLP", "", False)])
def test_unidade_compativel(produto, unidade, serve):
    assert ref.unidade_compativel(produto, unidade) is serve


def glp(chave, capacidade, preco=132.0):
    return compra(chave, GLP, siglaUnidadeFornecimento="BJ", capacidadeUnidadeFornecimento=capacidade, siglaUnidadeMedida="KG", precoUnitario=preco)


def test_botijao_de_13_compara_e_o_de_45_e_o_sem_capacidade_nao():
    """O mesmo código, três unidades. Só a que tem 13 kg escritos mede o que a ANP pesquisa. A sem capacidade nem entra nas estatísticas."""
    treze, quarenta_e_cinco, sem = comparar([glp(1, 13.0), glp(2, 45.0, 480.0), glp(3, 0.0)])
    assert (treze["comparados"], treze["referencias"][0]["mediana"]) == (1, 120.0)
    assert quarenta_e_cinco == {"produto": "GLP", "unidade": "botijão de 13 kg", "precos": 1, "unidade_compativel": False}
    assert sem is None


# ---------- comparação do grupo ----------

def test_so_o_mesmo_mes_e_a_mesma_uf():
    grupo, = comparar([compra(1, precoUnitario=6.6), compra(2, dataCompra="2026-10-31", precoUnitario=5.0), compra(3, dataCompra="2026-12-01"),
                       compra(4, estado="AP"), compra(5, estado="SP"), compra(6, estado=None), compra(7, dataCompra=None),
                       compra(8, dataCompra="2025-11-15")])
    assert (grupo["precos"], grupo["comparados"]) == (8, 2)
    assert grupo["sem_referencia"] == {"fora_do_periodo": 2, "poucos_postos": 2, "sem_data_ou_uf": 2}
    assert grupo["razao"] is None  # duas razões não dão mediana
    assert [(r["mes"], r["uf"], r["precos"], r["mediana"], r["postos"], r["coletas"]) for r in grupo["referencias"]] == [
        ("2026-11", "PA", 1, 6.0, 12, 36), ("2026-10", "PA", 1, 5.0, 12, 36)]


def test_razao_e_quartis():
    grupo, = comparar([compra(n, precoUnitario=6.0 * razao) for n, razao in enumerate((0.9, 0.95, 1.0, 1.1, 1.5), 1)])
    assert grupo["razao"] == {"q1": 0.95, "mediana": 1.0, "q3": 1.1} and grupo["comparados"] == ref.MINIMO_DE_COMPARACOES


def test_so_entra_preco_unitario_confirmado():
    fora = [{"criterioJulgamento": "D"}, {"percentualMaiorDesconto": 5.0}, {"criterioJulgamento": "0"}, {"precoUnitario": 0.0},
            {"precoUnitario": None}]
    grupo, = comparar([compra(1), *(compra(n, **campos) for n, campos in enumerate(fora, 2))])
    assert (grupo["precos"], grupo["comparados"]) == (1, 1)
    assert comparar([compra(1, criterioJulgamento="D")]) == [None]


@pytest.mark.parametrize("codigo", [461507, 461508, 461509, 461549, 461552, 461555, 100])
def test_outro_codigo_nao_tem_referencia(codigo):
    assert comparar([compra(1, codigo)]) == [None]


@pytest.mark.parametrize("codigo,mediana", [(GASOLINA, 6.0), (DIESEL_S10, 7.0), (DIESEL, 6.8)])
def test_cada_codigo_com_o_seu_produto(codigo, mediana):
    assert comparar([compra(1, codigo)])[0]["referencias"][0]["mediana"] == mediana


# ---------- site ----------

REGISTROS = [*(compra(9000 + n, precoUnitario=6.0 + n / 10) for n in range(1, 7)), compra(9007, criterioJulgamento="D", precoUnitario=1.0),
             compra(9008, estado="SP"), compra(9009, siglaUnidadeFornecimento=None), compra(9010, 461552, descricaoItem=f"DIESEL {ficticio.ATAQUE}"),
             glp(9011, 13.0), glp(9012, 45.0, 480.0),
             *ficticio.registros()[:30]]
SO_COM_A_ANP = {"dados/anp.json"}
MUDAM = {"dados.html", "metodologia.html", "feed.xml", "dados/novidades.json", "dados/manifesto.json", "dados/pdm/19737.json",
         "material/19737.html"}


@pytest.fixture(scope="module")
def sites(tmp_path_factory) -> dict[tuple[bool, bool], dict[str, bytes]]:
    """O mesmo site com e sem a ANP, com e sem o IPCA."""
    feitos = {}
    for com_anp in (False, True):
        for com_ipca in (False, True):
            pasta = tmp_path_factory.mktemp("site") / "s"
            medidas = gerar.gerar(carga(REGISTROS), cadastro(), pasta, serie=serie_do_ipca() if com_ipca else None, anp=serie() if com_anp else None)
            assert medidas["conciliacao"]["fechou"] and ("anp" in medidas) is com_anp
            feitos[(com_anp, com_ipca)] = {a.relative_to(pasta).as_posix(): a.read_bytes() for a in pasta.rglob("*") if a.is_file()}
    return feitos


@pytest.mark.parametrize("com_ipca", [False, True])
def test_so_mudam_as_paginas_de_combustivel_e_as_que_explicam(sites, com_ipca):
    """CSV, Parquet, conciliação, órgãos e os outros materiais saem com os mesmos bytes."""
    sem, com = sites[(False, com_ipca)], sites[(True, com_ipca)]
    assert set(com) - set(sem) == SO_COM_A_ANP and set(sem) <= set(com)
    assert {nome for nome in sem if sem[nome] != com[nome]} == MUDAM


def test_sem_a_serie_nada_fala_dela(sites):
    for arquivos in (sites[(False, False)], sites[(False, True)]):
        paginas_e_dados = {nome: conteudo for nome, conteudo in arquivos.items() if not nome.endswith((".css", ".js"))}
        assert not [nome for nome, conteudo in paginas_e_dados.items() if re.search(rb"\bANP\b|anp|varejo|bomba", conteudo)]


def material(sites, com_ipca=False) -> dict:
    return json.loads(sites[(True, com_ipca)]["dados/pdm/19737.json"])


def grupo_de(dados: dict, codigo: int, unidade: str) -> dict:
    return next(u for c in dados["codigos"] if c["codigo"] == codigo for u in c["unidades"] if u["unidade"] == unidade)


def test_a_comparacao_usa_o_preco_da_epoca_com_ou_sem_ipca(sites):
    sem, com = (grupo_de(material(sites, com_ipca), GASOLINA, "L") for com_ipca in (False, True))
    assert sem["anp"] == com["anp"] and "corrigido" in com and "corrigido" not in sem
    assert (com["anp"]["precos"], com["anp"]["comparados"]) == (7, 6) and com["anp"]["razao"]["mediana"] == round(6.35 / 6.0, 4)
    # O resto do grupo é o mesmo de uma geração sem a ANP.
    antes = grupo_de(json.loads(sites[(False, True)]["dados/pdm/19737.json"]), GASOLINA, "L")
    assert {campo: valor for campo, valor in com.items() if campo != "anp"} == antes


def blocos(sites, com_ipca=False) -> dict[str, str]:
    """O bloco da ANP de cada grupo, pelo identificador do grupo."""
    texto = sites[(True, com_ipca)]["material/19737.html"].decode()
    grupos = re.findall(r'<details class="grupo" id="([^"]+)".*?(?=<details class="grupo"|</main>)', texto, re.S)
    partes = re.split(r'<details class="grupo" id="[^"]+"', texto)[1:]
    return {nome: achado[0] for nome, parte in zip(grupos, partes) if (achado := re.search(r'<section class="varejo">.*?</section>', parte, re.S))}


def test_bloco_da_pagina(sites):
    por_grupo = blocos(sites)
    assert set(por_grupo) == {"codigo-461506-l", "codigo-461506-sem-unidade", "codigo-461652-bj-13-kg", "codigo-461652-bj-45-kg"}
    gasolina = por_grupo["codigo-461506-l"]
    for texto in ("Referência de varejo (ANP)", "gasolina comum, por litro", "Não é teto, nem preço de atacado, nem de licitação",
                  "<dd>1,06</dd>", "1,04 e 1,08", "6 de 7", "R$ 6,00", "Sem referência: 1 de mês e UF com menos de 5 postos pesquisados",
                  "de 10/2026 a 11/2026, baixada em 25/12/2026", "12 postos e 36 coletas",
                  '../metodologia.html#anp'):
        assert texto in gasolina, texto
    assert re.search(r'<th scope="row">11/2026' + FIM_DA_CELULA, gasolina)
    assert "IPCA" not in gasolina and "sem correção pelo IPCA" in blocos(sites, True)["codigo-461506-l"]
    for nome in ("codigo-461506-sem-unidade", "codigo-461652-bj-45-kg"):
        assert "não corresponde à que a ANP pesquisa" in por_grupo[nome] and "<dl" not in por_grupo[nome]
    assert "a razão não é calculada" in por_grupo["codigo-461652-bj-13-kg"] and "÷" not in por_grupo["codigo-461652-bj-13-kg"]


def test_metodologia_diz_o_que_a_referencia_e_e_o_que_ela_nao_e(sites):
    texto = " ".join(re.sub(r"<[^>]+>", "", sites[(True, False)]["metodologia.html"].decode()).split())
    for frase in ("Mede o que o consumidor paga na bomba. Não é teto, nem preço de atacado, nem de licitação",
                  "cada coleta semanal de um posto pesa igual",
                  "A média que a ANP publica é ponderada", "menos de 5 postos diferentes não viram referência", "Medicamentos não têm referência",
                  "não informa o EAN, o registro nem o código GGREM",
                  "gasolina comum (461506), diesel S10 (461548), diesel S500 (477915) e gás de cozinha (461652)",
                  "O botijão de 45 kg e o registro sem capacidade ficam sem referência", "A comparação não usa a correção pela inflação"):
        assert frase in texto, frase


def test_a_pagina_nao_diz_se_o_preco_e_bom_ou_ruim(sites):
    trecho = " ".join([*blocos(sites, True).values(), sites[(True, True)]["metodologia.html"].decode().split('id="anp"')[1].split("<h2")[0]]).lower()
    assert not re.search(r"\bcar[oa]s?\b|\bbarat[oa]s?\b|sobrepre|economi|vantaj|exagerad|indevid|abusiv|adequad", trecho)


class Marcas(HTMLParser):
    def __init__(self):
        super().__init__()
        self.marcas = []

    def handle_starttag(self, tag, attrs):
        self.marcas.append((tag, dict(attrs)))


def test_politica_de_conteudo_e_escape(sites):
    for nome in ("material/19737.html", "metodologia.html", "dados.html"):
        texto = sites[(True, True)][nome].decode()
        leitor = Marcas()
        leitor.feed(texto)
        assert "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; " in texto and ficticio.ATAQUE not in texto
        assert all(atributos.get("src") for tag, atributos in leitor.marcas if tag == "script")
        assert not [1 for _, atributos in leitor.marcas if "style" in atributos or any(atributo.startswith("on") for atributo in atributos)]
        fora = {atributos["href"] for tag, atributos in leitor.marcas if tag == "a" and atributos.get("href", "").startswith("http")}
        assert all(re.match(r"https://(?:www\.gov\.br/anp/|cnetmobile\.estaleiro\.serpro\.gov\.br/|dados\.gov\.br/dados/(?:conjuntos-dados|organizacoes/visualizar)/)", endereco)
                   for endereco in fora)
    assert "&lt;script&gt;" in sites[(True, True)]["material/19737.html"].decode()


def test_texto_hostil_no_json_do_material_sai_escapado():
    """O JSON é nosso, mas a página não confia nele."""
    hostil = ficticio.ATAQUE
    anp = {"produto": "GASOLINA", "unidade": hostil, "precos": 1, "unidade_compativel": True, "comparados": 1, "razao": None,
           "sem_referencia": dict.fromkeys(("fora_do_periodo", "poucos_postos", "sem_data_ou_uf"), 0),
           "referencias": [{"mes": "2026-11", "uf": hostil, "precos": 1, "mediana": 6.0, "q1": 5.0, "q3": 7.0, "postos": 5, "coletas": 9}]}
    texto = site._referencia_de_varejo(anp, serie().procedencia(), False)
    assert "<script" not in texto and texto.count("&lt;script&gt;") == 2


def test_muitas_referencias_nao_enchem_a_pagina():
    resumos = [resumo(f"{ano}-{mes:02d}") for ano in range(2023, 2027) for mes in range(1, 13)]
    grupo, = comparar([compra(n, dataCompra=f"{r.mes}-10") for n, r in enumerate(resumos, 1)], serie(*resumos))
    texto = site._referencia_de_varejo(grupo, serie(*resumos).procedencia(), False)
    assert len(grupo["referencias"]) == 48 and texto.count("<tr>") == 1 + site.REFERENCIAS_NA_PAGINA
    assert "As 30 mais recentes de 48; todas no JSON" in texto
    meses = re.findall(r'<th scope="row">(.*?)' + FIM_DA_CELULA, texto)
    assert len(meses) == site.REFERENCIAS_NA_PAGINA and "12/2026" in meses and "01/2023" not in meses


def test_nenhum_arquivo_do_site_diz_qual_posto_foi_pesquisado(tmp_path):
    """Da leitura do CSV até a página, com postos fictícios fáceis de achar."""
    linhas = [linha_da_anp(preco="6,00", posto=posto(n), dia=f"{10 + semana}/11/2026") for n in range(6) for semana in (0, 7)]
    lidas = ref.agregar_anp(ref.ler_anp([arquivo(tmp_path, linhas)]))
    gerar.gerar(carga(REGISTROS), cadastro(), tmp_path / "site", anp=ref.montar_anp(lidas.values(), [procedencia()]))
    conteudo = json.loads((tmp_path / "site" / "dados" / "anp.json").read_text(encoding="utf-8"))
    assert [(r["postos"], r["coletas"]) for r in conteudo["resumos"]] == [(6, 12)]
    for caminho in (tmp_path / "site").rglob("*"):
        if caminho.is_file():
            bruto = caminho.read_bytes()
            assert not any(segredo.encode() in bruto for segredo in (*Anp.SEGREDOS, "44.555.666", "BRANCA")), caminho.name


def test_gerador_recusa_a_serie_ruim_antes_de_ler_a_carga(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gerar, "entrada", lambda *_: pytest.fail("leu a carga antes de conferir a série"))
    (tmp_path / "anp.json").write_text("{}", encoding="utf-8")
    with pytest.raises(SystemExit) as fim:
        gerar.main(["--anp", str(tmp_path / "anp.json"), "--saida", str(tmp_path / "site")])
    assert fim.value.code == 2 and "ANP" in capsys.readouterr().err and not (tmp_path / "site").exists()


def test_linha_de_comando_do_gerador(tmp_path, monkeypatch, capsys):
    ref.salvar_anp(serie(), tmp_path / "anp.json")
    monkeypatch.setattr(gerar, "entrada", lambda *_: (carga(REGISTROS), cadastro(), None))
    assert gerar.main(["--anp", str(tmp_path / "anp.json"), "--saida", str(tmp_path / "site")]) == 0
    medidas = json.loads(capsys.readouterr().out)
    # Seis de gasolina e um botijão de 13 kg. Ficam de fora a compra de SP, a sem unidade e o botijão de 45 kg.
    assert (medidas["anp"]["precos_comparados"], medidas["anp"]["precos_sem_referencia"]) == (7, 3)
    manifesto = json.loads((tmp_path / "site" / "dados" / "manifesto.json").read_text(encoding="utf-8"))
    assert manifesto["anp"] == medidas["anp"] and "dados/anp.json" in {a["arquivo"] for a in manifesto["arquivos"]}
    assert manifesto["anp"]["sha256_conteudo"] == serie().conteudo["sha256_conteudo"]


def test_referencia_da_anp_cobre_o_mes_inteiro():
    referencia = ref.referencia_da_anp(serie().resumos, "2026-11", "PA", "GASOLINA")
    assert (referencia.de, referencia.ate) == (date(2026, 11, 1), date(2026, 11, 30))
