"""Avisos de novos dados: o histórico em JSON, o acúmulo entre versões, o feed em Atom e o que fica fora dos buscadores. Fictício e sem rede."""
import copy
import html
import json
import re
import shutil
import socket
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

import pytest

from observatorio import coletar, exportar, fornecedores, gerar, novidades, publicar, site
from observatorio.retiradas import Retiradas
from tests import ficticio
from tests.test_observatorio_acervo import A, B, NOVOS_DE_A, REGISTROS_DE_A, REGISTROS_DE_B, cadastro, carga, segredos_em
from tests.test_observatorio_acervo import publicar as publicar_rodada
from tests.test_observatorio_anp_no_site import serie as serie_da_anp
from tests.test_observatorio_coletar import _refazer_indices, _refazer_manifesto, gravar, ler
from tests.test_observatorio_ipca import serie as serie_do_ipca
from tests.test_observatorio_publicar import PUBLICACAO, _rodar_o_job, runner  # noqa: F401  runner é uma fixture
from tests.test_observatorio_site import Leitor

ATOM = "{http://www.w3.org/2005/Atom}"
BASE = "https://exemplo.github.io/observatorio"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


# ---------- rodadas ----------

@pytest.fixture(scope="module")
def so_a(tmp_path_factory):
    return publicar_rodada(tmp_path_factory.mktemp("a"), carga(REGISTROS_DE_A, A, dia="2026-11-13"), cadastro())


@pytest.fixture(scope="module")
def a_mais_b(tmp_path_factory, so_a):
    return publicar_rodada(tmp_path_factory.mktemp("ab"), carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12"), so_a.anexos)


@pytest.fixture(scope="module")
def terceira(tmp_path_factory, a_mais_b):
    """A classe A é coletada de novo, com menos registros, e a B é mantida."""
    return publicar_rodada(tmp_path_factory.mktemp("3"), carga(NOVOS_DE_A, A, dia="2026-12-28"), cadastro("2026-12"), a_mais_b.anexos)


def entradas(rodada) -> list[dict]:
    return ler(rodada.site / "dados" / "novidades.json")["entradas"]


def feed(rodada) -> ElementTree.Element:
    return ElementTree.fromstring((rodada.site / "feed.xml").read_text(encoding="utf-8"))


def classe(codigo: int, nome: str, registros: int, materiais: int = 1, **diferencas) -> dict:
    return {"classe": codigo, "nome": nome, "registros": registros, "materiais": materiais, **diferencas}


DE_A, DE_B = "ARTIGOS DE EXEMPLO", "OUTRA CLASSE"


# ---------- o que mudou em cada rodada ----------

def test_primeira_carga(so_a):
    unica, = entradas(so_a)
    assert re.fullmatch(r"2026-11-13-[0-9a-f]{8}", unica.pop("id"))
    assert unica == {
        "atualizado_em": "2026-11-13T04:14:12Z", "registros": 58, "materiais": 1, "periodo": ["2026-01-15", "2026-06-15"],
        "cadastro_do_cnpj": "2026-11", "versao_anterior": None, "classes_novas": [classe(A, DE_A, 58)], "classes_atualizadas": [],
        "classes_mantidas": [], "classes_que_sairam": []}


def test_classe_nova_sobre_a_versao_anterior(a_mais_b, so_a):
    nova, antiga = entradas(a_mais_b)
    assert antiga == entradas(so_a)[0]  # a entrada de antes viaja nos anexos e não muda
    assert nova["versao_anterior"] == {"registros": 58, "materiais": 1, "delta_registros": 8, "delta_materiais": 1}
    assert (nova["registros"], nova["materiais"], nova["atualizado_em"]) == (66, 2, "2026-12-20T04:14:12Z")
    assert (nova["classes_novas"], nova["classes_atualizadas"], nova["classes_mantidas"], nova["classes_que_sairam"]) == (
        [classe(B, DE_B, 8)], [], [A], [])


def test_classe_atualizada_traz_a_diferenca(terceira, a_mais_b):
    nova, *resto = entradas(terceira)
    assert resto == entradas(a_mais_b)
    assert nova["classes_atualizadas"] == [classe(A, DE_A, 26, delta_registros=-32, delta_materiais=0)]
    assert (nova["classes_novas"], nova["classes_mantidas"], nova["classes_que_sairam"]) == ([], [B], [])
    assert nova["versao_anterior"] == {"registros": 66, "materiais": 2, "delta_registros": -32, "delta_materiais": 0}


def test_classe_que_a_fonte_nao_devolve_mais(tmp_path, a_mais_b):
    rodada = publicar_rodada(tmp_path, carga(NOVOS_DE_A, A, B, dia="2026-12-28"), cadastro("2026-12"), a_mais_b.anexos)
    nova = entradas(rodada)[0]
    assert nova["classes_que_sairam"] == [classe(B, DE_B, 8)] and nova["classes_mantidas"] == []
    assert nova["versao_anterior"]["delta_materiais"] == -1
    assert "Saiu: classe 8110, OUTRA CLASSE, a fonte não devolveu mais registros dela, e antes eram 8." in site.classes_da_novidade(nova)


def test_nova_atualizada_e_mantida_na_mesma_rodada(tmp_path, a_mais_b):
    outra = [{**r, "idItemCompra": r["idItemCompra"] + 700, "codigoClasse": 9130, "nomeClasse": "TERCEIRA", "codigoPdm": 700 + n % 2,
              "codigoItemCatalogo": 300 + n % 2} for n, r in enumerate(REGISTROS_DE_B[:4])]
    rodada = publicar_rodada(tmp_path, carga([*NOVOS_DE_A, *outra], A, 9130, dia="2026-12-28"), cadastro("2026-12"), a_mais_b.anexos)
    nova = entradas(rodada)[0]
    assert nova["classes_novas"] == [classe(9130, "TERCEIRA", 4, 2)] and nova["classes_mantidas"] == [B]
    assert [c["classe"] for c in nova["classes_atualizadas"]] == [A] and nova["materiais"] == 4
    assert site.titulo_da_novidade(nova) == "28/12/2026: 1 classe nova e 1 classe atualizada"


def test_series_so_aparecem_quando_usadas(tmp_path):
    gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "com", serie=serie_do_ipca(), anp=serie_da_anp())
    gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "sem")
    com, sem = (ler(tmp_path / nome / "dados" / "novidades.json")["entradas"][0] for nome in ("com", "sem"))
    assert com["ipca"] == {"referencia": "2026-11"} and com["anp"] == {"mes_min": "2026-10", "mes_max": "2026-11"}
    assert not {"ipca", "anp"} & set(sem) and com["id"] != sem["id"]
    assert {campo: valor for campo, valor in com.items() if campo not in ("id", "ipca", "anp")} == {
        campo: valor for campo, valor in sem.items() if campo != "id"}
    frases = " ".join(site.frases_da_novidade(com))
    assert "corrigidos pelo IPCA para 11/2026" in frases and "bomba da ANP de 10/2026 a 11/2026" in frases


def test_mesma_carga_da_os_mesmos_bytes(tmp_path, so_a):
    outra = publicar_rodada(tmp_path, carga(REGISTROS_DE_A[::-1], A, dia="2026-11-13"), cadastro())
    for nome in ("dados/novidades.json", "feed.xml", "dados.html"):
        assert (outra.site / nome).read_bytes() == (so_a.site / nome).read_bytes()


# ---------- história entre versões ----------

def tirar_novidades(anexos: Path) -> None:
    """Deixa a pasta como a de uma versão de antes do histórico, com os índices certos."""
    (anexos / "novidades.json").unlink()
    for nome, campo in (("manifesto.json", "arquivo"), ("release-manifesto.json", "origem")):
        conteudo = ler(anexos / nome)
        conteudo["arquivos"] = [arquivo for arquivo in conteudo["arquivos"] if arquivo[campo] != "dados/novidades.json"]
        gravar(anexos / nome, conteudo)
    _refazer_indices(anexos)


@pytest.fixture
def base(so_a, tmp_path) -> Path:
    return Path(shutil.copytree(so_a.anexos, tmp_path / "base"))


def test_versao_antiga_sem_historico_serve_de_base(tmp_path, base, a_mais_b):
    tirar_novidades(base)
    assert coletar.verificar_release(base)["registros"] == 58 and coletar.carregar_base(base).novidades == ()
    rodada = publicar_rodada(tmp_path / "2", carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12"), base)
    # A lista começa aqui, e a diferença para a versão antiga já sai certa.
    assert entradas(rodada) == entradas(a_mais_b)[:1] and len(feed(rodada).findall(f"{ATOM}entry")) == 1
    assert len(coletar.carregar_base(rodada.anexos).novidades) == 1


def entrada_de(dia: str, **campos) -> dict:
    dados = {"atualizado_em": f"{dia}T04:14:12Z", "registros": 58, "materiais": 1, "periodo": None, "cadastro_do_cnpj": None, "versao_anterior": None,
             "classes_novas": [classe(A, DE_A, 58)], "classes_atualizadas": [], "classes_mantidas": [], "classes_que_sairam": [], **campos}
    return {"id": novidades._identificar(dados), **dados}


def test_historico_para_no_maximo(tmp_path, base, so_a):
    antigas = [entrada_de(f"2025-{1 + n // 28:02d}-{1 + n % 28:02d}") for n in reversed(range(novidades.MAXIMO_DE_ENTRADAS - 1))]
    gravar(base / "novidades.json", novidades.acumular(entradas(so_a)[0], antigas))
    _refazer_indices(base)
    assert len(coletar.carregar_base(base).novidades) == novidades.MAXIMO_DE_ENTRADAS == 50
    rodada = publicar_rodada(tmp_path / "2", carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12"), base)
    feitas = entradas(rodada)
    assert len(feitas) == 50 and feitas[1:] == [entradas(so_a)[0], *antigas[:-1]]  # só a mais antiga sai
    assert len(feed(rodada).findall(f"{ATOM}entry")) == 50 and (rodada.site / "feed.xml").stat().st_size < 100_000


def test_entrada_igual_nao_se_repete():
    uma, outra = entrada_de("2026-01-01"), entrada_de("2026-01-02")
    assert novidades.acumular(uma, [outra, copy.deepcopy(uma)])["entradas"] == [uma, outra]


# ---------- conferência do histórico ----------

def _na_primeira(**campos):
    return lambda conteudo: conteudo["entradas"][0].update(campos)


def _na_classe(campo: str, **campos):
    return lambda conteudo: conteudo["entradas"][0][campo][0].update(campos)


# Com o id refeito, cada uma destas é só outra entrada válida. Sem refazer, são recusadas.
MEXIDAS_NO_VALOR = [_na_primeira(atualizado_em="2026-12-29T04:14:12Z"), _na_primeira(cadastro_do_cnpj=None),
                    _na_classe("classes_atualizadas", nome="OUTRO NOME"), lambda conteudo: conteudo["entradas"][0].pop("ipca")]
MEXIDAS = [
    _na_primeira(fornecedor="FULANA SECRETA"), _na_primeira(registros="26"), _na_primeira(registros=True), _na_primeira(registros=-1),
    _na_primeira(materiais=3), _na_primeira(atualizado_em="ontem"), _na_primeira(atualizado_em="2026-13-40T04:14:12Z"),
    _na_primeira(atualizado_em="2026-12-28"), _na_primeira(periodo=["2026-02-30", "2026-03-01"]), _na_primeira(periodo=["2026-03-01", "2026-02-01"]),
    _na_primeira(periodo=[1, 2]), _na_primeira(periodo="2026"), _na_primeira(cadastro_do_cnpj="2026-13"), _na_primeira(versao_anterior=None),
    _na_primeira(versao_anterior={"registros": 66, "materiais": 2, "delta_registros": 1, "delta_materiais": 0}),
    _na_primeira(versao_anterior={"registros": 66, "materiais": 2, "delta_registros": -32, "delta_materiais": False}),
    _na_primeira(classes_mantidas=[A]), _na_primeira(classes_mantidas=["8110"]), _na_primeira(classes_mantidas={}), _na_primeira(classes_novas=None),
    _na_primeira(ipca={}), _na_primeira(ipca=None), _na_primeira(ipca={"referencia": "x"}), _na_primeira(anp={"mes_min": "2026-01"}),
    _na_classe("classes_atualizadas", cnpj=ficticio.DISTRIBUIDORA), _na_classe("classes_atualizadas", classe="7510"),
    _na_classe("classes_atualizadas", nome=1), _na_classe("classes_atualizadas", delta_registros="-32"),
    _na_classe("classes_atualizadas", registros=1.5),
    lambda conteudo: conteudo["entradas"][0].pop("classes_novas"), lambda conteudo: conteudo.update(versao=2),
    lambda conteudo: conteudo.update(versao=True), lambda conteudo: conteudo.update(a_mais=1), lambda conteudo: conteudo.update(entradas=[]),
    lambda conteudo: conteudo.update(entradas={}), lambda conteudo: conteudo["entradas"].append(conteudo["entradas"][0]),
    lambda conteudo: conteudo.update(entradas=[entrada_de(f"2025-{1 + n // 28:02d}-{1 + n % 28:02d}") for n in range(51)])]


@pytest.mark.parametrize("mexer,com_id_refeito",
                         [*((mexer, False) for mexer in MEXIDAS_NO_VALOR + MEXIDAS), *((mexer, True) for mexer in MEXIDAS)])
def test_historico_adulterado_e_recusado(terceira, mexer, com_id_refeito):
    original = ler(terceira.site / "dados" / "novidades.json")
    original["entradas"][0]["ipca"] = {"referencia": "2026-11"}
    original["entradas"][0] = {"id": novidades._identificar({c: v for c, v in original["entradas"][0].items() if c != "id"}),
                               **{c: v for c, v in original["entradas"][0].items() if c != "id"}}
    assert len(novidades.conferir(original)) == 3
    conteudo = copy.deepcopy(original)
    mexer(conteudo)
    if com_id_refeito and isinstance(conteudo["entradas"], list) and conteudo["entradas"]:
        primeira = conteudo["entradas"][0]
        try:
            primeira["id"] = novidades._identificar({c: v for c, v in primeira.items() if c != "id"})
        except (TypeError, KeyError):
            pass  # sem data não há como refazer
    with pytest.raises(novidades.NovidadesInvalidas) as erro:
        novidades.conferir(conteudo)
    assert "SECRETA" not in str(erro.value) and ficticio.DISTRIBUIDORA not in str(erro.value)


def test_site_nao_e_montado_com_um_historico_adulterado(tmp_path):
    gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "s")
    caminho = tmp_path / "s" / "dados" / "novidades.json"
    conteudo = ler(caminho)
    conteudo["entradas"][0]["registros"] += 1
    gravar(caminho, conteudo)
    with pytest.raises(novidades.NovidadesInvalidas):
        site.gerar_site(tmp_path / "s", tmp_path / "fichas")


@pytest.mark.parametrize("conteudo", [None, [], "x", {}, {"entradas": []}])
def test_documento_que_nao_e_o_historico(conteudo):
    with pytest.raises(novidades.NovidadesInvalidas, match="formato"):
        novidades.conferir(conteudo)


def test_versao_com_historico_que_nao_e_dela_e_recusada(base):
    """O hash está certo e a entrada é válida, mas fala de outra contagem."""
    gravar(base / "novidades.json", novidades.acumular(entrada_de("2026-11-13", registros=59), ()))
    _refazer_indices(base)
    with pytest.raises(coletar.ReleaseInvalido, match="não descreve estes registros"):
        coletar.verificar_release(base)


@pytest.mark.parametrize("estrago", [
    lambda b: (b / "novidades.json").write_text("{", encoding="utf-8"), lambda b: gravar(b / "novidades.json", {"entradas": []})])
def test_versao_com_historico_quebrado_e_recusada(base, estrago):
    estrago(base)
    _refazer_indices(base)
    with pytest.raises(coletar.ReleaseInvalido, match="histórico de novidades"):
        coletar.verificar_release(base)


def test_historico_que_so_um_dos_indices_declara_e_recusado(base):
    manifesto = ler(base / "manifesto.json")
    manifesto["arquivos"] = [arquivo for arquivo in manifesto["arquivos"] if arquivo["arquivo"] != "dados/novidades.json"]
    gravar(base / "manifesto.json", manifesto)
    _refazer_indices(base)
    with pytest.raises(coletar.ReleaseInvalido, match="não descrevem os mesmos arquivos"):
        coletar.verificar_release(base)


@pytest.mark.parametrize("mudar", [
    lambda site_: gravar(site_ / "dados/novidades.json", novidades.acumular(entrada_de("2026-11-13", periodo=["2026-01-15", "2026-06-15"]), ())),
    lambda site_: gravar(site_ / "dados/novidades.json",
                         novidades.acumular(ler(site_ / "dados/novidades.json")["entradas"][0], [entrada_de("2025-01-01")]))],
    ids=["outra-rodada", "historico-inventado"])
def test_preparar_release_confere_o_historico_do_site(tmp_path, mudar):
    tratados = gerar.tratar(carga(REGISTROS_DE_A, A), cadastro())
    gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "site")
    mudar(tmp_path / "site")
    _refazer_manifesto(tmp_path / "site")
    with pytest.raises(coletar.ReleaseInvalido, match="histórico de novidades do site"):
        coletar.preparar_release(tmp_path / "site", tmp_path / "anexos", tratados)
    assert not (tmp_path / "anexos").exists()


def test_preparar_release_dispensa_as_series(tmp_path):
    """O passo não recebe --ipca nem --anp. O histórico do site diz se elas foram usadas, e o resto é conferido."""
    gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "site", serie=serie_do_ipca(), anp=serie_da_anp())
    coletar.preparar_release(tmp_path / "site", tmp_path / "anexos", gerar.tratar(carga(REGISTROS_DE_A, A), cadastro()))
    assert coletar.carregar_base(tmp_path / "anexos").novidades[0]["ipca"] == {"referencia": "2026-11"}


# ---------- feed ----------

def test_feed_tem_o_que_o_atom_exige(terceira):
    bruto = (terceira.site / "feed.xml").read_bytes()
    assert bruto.startswith(b'<?xml version="1.0" encoding="UTF-8"?>\n') and b"\r" not in bruto
    raiz = ElementTree.fromstring(bruto)
    assert raiz.tag == f"{ATOM}feed" and raiz.get("{http://www.w3.org/XML/1998/namespace}lang") == "pt-BR"
    for elemento in (raiz, *raiz.findall(f"{ATOM}entry")):
        for obrigatorio in ("id", "title", "updated"):
            achados = elemento.findall(f"{ATOM}{obrigatorio}")
            assert len(achados) == 1 and achados[0].text.strip()
        assert datetime.fromisoformat(elemento.find(f"{ATOM}updated").text).tzinfo is not None
        assert [link.get("rel") for link in elemento.findall(f"{ATOM}link")] in (["self", "alternate"], ["alternate"])
    assert raiz.find(f"{ATOM}author/{ATOM}name").text == site.NOME
    da_pagina = entradas(terceira)
    feitas = raiz.findall(f"{ATOM}entry")
    assert len(feitas) == len(da_pagina) == 3 and len({f.find(f"{ATOM}id").text for f in feitas}) == 3
    assert [f.find(f"{ATOM}updated").text for f in feitas] == [e["atualizado_em"] for e in da_pagina]
    assert raiz.find(f"{ATOM}updated").text == max(e["atualizado_em"] for e in da_pagina)
    assert feitas[0].find(f"{ATOM}title").text == "28/12/2026: 1 classe atualizada"
    assert feitas[0].find(f"{ATOM}summary").text == (
        "O acervo passou de 66 para 34 registros e continua com 2 materiais. 1 outra classe não foi coletada de novo e continua no site. "
        "Compras de 01/07/2025 a 15/06/2026.")


def test_sem_o_endereco_do_site_o_feed_usa_identificador_proprio_e_link_relativo(a_mais_b):
    raiz = feed(a_mais_b)
    ids = [elemento.text for elemento in raiz.iter(f"{ATOM}id")]
    # RFC 4151: tag, dois-pontos, um domínio, vírgula, uma data e o resto.
    assert all(re.fullmatch(r"tag:[a-z0-9.-]+\.[a-z]+,2026(?:-[0-9]{2}){0,2}:[A-Za-z0-9/.-]+", valor) for valor in ids)
    assert len(set(ids)) == 3 and ids[1:] == [f'{site.TAG_DO_FEED}/novidade/{e["id"]}' for e in entradas(a_mais_b)]
    links = [link.get("href") for link in raiz.iter(f"{ATOM}link")]
    assert links == ["feed.xml", "dados.html#novidades", *(f'dados.html#novidade-{e["id"]}' for e in entradas(a_mais_b))]


def test_com_o_endereco_do_site_tudo_e_absoluto(tmp_path, a_mais_b):
    gerar.gerar(carga(REGISTROS_DE_B, B, dia="2026-12-20"), cadastro("2026-12"), tmp_path / "s", anterior=coletar.carregar_base(
        shutil.copytree(a_mais_b.anexos, tmp_path / "base")), url_base="https://Exemplo.GitHub.io/observatorio/")
    raiz = ElementTree.fromstring((tmp_path / "s" / "feed.xml").read_text(encoding="utf-8"))
    enderecos = [link.get("href") for link in raiz.iter(f"{ATOM}link")]
    ids = [elemento.text for elemento in raiz.iter(f"{ATOM}id")]
    assert ids[0] == enderecos[0] == f"{BASE}/feed.xml" and enderecos[1] == f"{BASE}/dados.html#novidades"
    assert ids[1:] == enderecos[2:] and all(valor.startswith(f"{BASE}/dados.html#novidade-") for valor in ids[1:]) and len(ids) == 4
    # Fora do feed e do mapa, o endereço só entra no cabeçalho das páginas: os links entre elas continuam relativos, e os dados não mudam.
    outros = [a for a in (tmp_path / "s").rglob("*") if a.is_file() and a.name not in ("feed.xml", "sitemap.xml")]
    assert outros and not [a.name for a in outros if b"github.io/observatorio" in a.read_bytes().split(b"</head>")[-1]]


def test_links_do_feed_existem_na_pagina(terceira):
    pagina = (terceira.site / "dados.html").read_text(encoding="utf-8")
    for link in feed(terceira).iter(f"{ATOM}link"):
        arquivo, _, parte = link.get("href").partition("#")
        assert (terceira.site / arquivo).is_file() and (not parte or f'id="{parte}"' in pagina)


HOSTIL = 'A & B <script>alert("x")</script> \'aspas\' "duplas" ]]> &amp;'


def test_texto_da_fonte_chega_escapado_ao_feed_e_a_pagina(tmp_path):
    registros = [{**r, "nomeClasse": HOSTIL} for r in REGISTROS_DE_A]
    rodada = publicar_rodada(tmp_path, carga(registros, A), cadastro())
    bruto = (rodada.site / "feed.xml").read_text(encoding="utf-8")
    conteudo = feed(rodada).find(f"{ATOM}entry/{ATOM}content")
    assert "<script" not in bruto and conteudo.get("type") == "html" and "<script" not in conteudo.text
    leitor = Leitor(conteudo.text)
    assert HOSTIL in "".join(leitor.texto) and {marca for marca, _ in leitor.marcas} == {"p", "ul", "li"}
    pagina = (rodada.site / "dados.html").read_text(encoding="utf-8")
    assert "<script>alert" not in pagina and HOSTIL in "".join(Leitor(pagina).texto)


@pytest.mark.parametrize("caractere", ["\x00", "\x0b", "\x1f", "\ufffe", "\uffff"])
def test_caractere_que_o_xml_nao_aceita_nao_quebra_o_feed(caractere):
    texto = site.feed_de_novidades((entrada_de("2026-01-01", classes_novas=[classe(A, f"NOME{caractere}COM", 58)]),))
    assert "NOMECOM" in ElementTree.fromstring(texto).find(f"{ATOM}entry/{ATOM}content").text


def test_data_do_feed_e_a_mais_nova_mesmo_fora_de_ordem():
    """Uma coleta antiga publicada depois não faz o feed voltar no tempo."""
    texto = site.feed_de_novidades((entrada_de("2026-01-01"), entrada_de("2026-03-01")))
    assert ElementTree.fromstring(texto).find(f"{ATOM}updated").text == "2026-03-01T04:14:12Z"


# ---------- textos ----------

@pytest.mark.parametrize("antes,frase", [
    (None, "O acervo tem 58 registros de 1 material."),
    ({"registros": 58, "materiais": 1, "delta_registros": 0, "delta_materiais": 0}, "O acervo continua com 58 registros de 1 material."),
    ({"registros": 1000, "materiais": 3, "delta_registros": -942, "delta_materiais": -2},
     "O acervo passou de 1.000 para 58 registros e de 3 para 1 material."),
    ({"registros": 58, "materiais": 3, "delta_registros": 0, "delta_materiais": -2},
     "O acervo continua com 58 registros e passou de 3 para 1 material.")])
def test_frase_do_acervo(antes, frase):
    assert site.frases_da_novidade(entrada_de("2026-01-01", versao_anterior=antes))[0] == frase


def test_diferenca_por_classe_em_texto():
    atualizadas = [classe(1, "UM", 10, 2, delta_registros=3, delta_materiais=-1), classe(2, None, 1, 1, delta_registros=0, delta_materiais=0)]
    assert site.classes_da_novidade(entrada_de("2026-01-01", classes_novas=[], classes_atualizadas=atualizadas)) == [
        "Atualizada: classe 1, UM, 10 registros de 2 materiais (+3 registros e −1 material).",
        "Atualizada: classe 2, 1 registro de 1 material (sem mudança na contagem)."]


def test_pagina_corta_a_lista_longa_de_classes_e_o_feed_traz_todas():
    muitas = entrada_de("2026-01-01", classes_novas=[classe(n, f"NOME {n}", 1) for n in range(1, 11)])
    secao = site._novidades((muitas,))
    assert "NOME 6" in secao and "NOME 7" not in secao and "e mais 4 classes, no arquivo" in secao
    assert "NOME 10" in site.feed_de_novidades((muitas,))


# ---------- endereço do site ----------

@pytest.mark.parametrize("valor,esperado", [
    ("https://exemplo.org", "https://exemplo.org"), ("https://exemplo.org/", "https://exemplo.org"),
    ("https://Exemplo.ORG/Pasta/", "https://exemplo.org/Pasta"),
    ("https://a-b.exemplo.org/x/y_z~1", "https://a-b.exemplo.org/x/y_z~1"), (None, None)])
def test_endereco_do_site_valido(valor, esperado):
    assert novidades.url_base_valida(valor) == esperado


INVALIDOS = ["", "http://exemplo.org", "HTTP://exemplo.org", "javascript:alert(1)", "//exemplo.org", "exemplo.org", "https://", "https://exemplo",
             "https://-exemplo.org", "https://exemplo..org", "https://exemplo.org//x", "https://exemplo.org/../x", "https://exemplo.org/./x",
             "https://exemplo.org/?a=1", "https://exemplo.org/#x", "https://exemplo.org:8443", "https://usuario:senha@exemplo.org",
             "https://exemplo.org/ x",
             "https://exemplo.org/\n", " https://exemplo.org", 'https://exemplo.org/"x', "https://exemplo.org/<b>", "https://exemplo.org/&x",
             "https://exemplo.org/ação", "https://exemplo\u017f.org", "file:///c:/x", "data:text/html,x"]


@pytest.mark.parametrize("valor", INVALIDOS)
def test_endereco_do_site_invalido(valor):
    with pytest.raises(novidades.UrlInvalida, match="https"):
        novidades.url_base_valida(valor)
    with pytest.raises(novidades.UrlInvalida):
        gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), Path("nao-existe"), url_base=valor)
    assert not Path("nao-existe").exists()


def test_linha_de_comando_confere_o_endereco_antes_de_ler_a_carga(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gerar, "entrada", lambda *_: pytest.fail("leu a carga antes de conferir o endereço"))
    with pytest.raises(SystemExit) as fim:
        gerar.main(["--url-base", "http://exemplo.org", "--saida", str(tmp_path / "s")])
    assert fim.value.code == 2 and "precisa ser https" in capsys.readouterr().err and not (tmp_path / "s").exists()
    monkeypatch.setattr(gerar, "entrada", lambda *_: (carga(REGISTROS_DE_A, A), cadastro(), None))
    assert gerar.main(["--url-base", BASE + "/", "--saida", str(tmp_path / "s")]) == 0
    assert f"<id>{BASE}/feed.xml</id>" in (tmp_path / "s" / "feed.xml").read_text(encoding="utf-8")


# ---------- páginas ----------

def paginas(rodada) -> dict[str, str]:
    return {a.relative_to(rodada.site).as_posix(): a.read_text(encoding="utf-8") for a in rodada.site.rglob("*.html")}


def test_so_a_lista_e_as_paginas_de_fornecedor_ficam_fora_dos_buscadores(a_mais_b):
    das_paginas = paginas(a_mais_b)
    fora = {nome for nome, conteudo in das_paginas.items() if [m for m in Leitor(conteudo).de("meta") if m.get("name") == "robots"]}
    de_fornecedor = {nome for nome in das_paginas if nome.startswith("fornecedor/")}
    assert len(de_fornecedor) == 3 and fora == {"fornecedores.html", *de_fornecedor}
    for nome in fora:
        assert [m for m in Leitor(das_paginas[nome]).de("meta") if m.get("name") == "robots"] == [{"name": "robots", "content": "noindex"}]
        assert das_paginas[nome].count('<meta name="robots" content="noindex">') == 1
    indexaveis = set(das_paginas) - fora
    assert {"index.html", "materiais.html", "material/500.html", "orgaos.html", "orgao/070014.html",
            "qualidade.html", "dados.html", "metodologia.html"} <= indexaveis
    for nome in indexaveis:
        assert "noindex" not in das_paginas[nome]
    metodologia = " ".join(das_paginas["metodologia.html"].split())
    assert ("a lista de fornecedores e as páginas de cada fornecedor pedem para não aparecer em resultados de busca" in metodologia
            and "nas de material e de órgão quem vendeu aparece só pelo CNPJ" in metodologia)
    # O texto diz a verdade: nenhuma razão social em página que os buscadores leem, e todas nas que ficam fora deles.
    nomes = {f["nome"] for f in json.loads((a_mais_b.site / "dados/fornecedores.json").read_text(encoding="utf-8"))["fornecedores"]}
    assert len(nomes) == 3
    for razao in map(html.escape, nomes):
        assert not [nome for nome in indexaveis if razao in das_paginas[nome]]
        assert razao in das_paginas["fornecedores.html"]
    raiz = Path(site.__file__).resolve().parent.parent
    for arquivo in (*a_mais_b.site.rglob("robots.txt"), *site.ESTATICOS.rglob("robots.txt"), raiz / "robots.txt"):
        assert not arquivo.exists() or "disallow" not in arquivo.read_text(encoding="utf-8").lower()
    assert not (a_mais_b.site / "robots.txt").exists()


def test_lista_de_fornecedores_leva_noindex_tambem_quando_vazia(tmp_path):
    sem_cadastro = publicar_rodada(tmp_path / "sem-cadastro", carga(REGISTROS_DE_A, A), fornecedores.SEM_CADASTRO)
    so_mei = [ficticio.registro(1, niFornecedor=ficticio.MEI, nomeFornecedor=f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}")]
    sem_fornecedor_com_nome = publicar_rodada(tmp_path / "sem-nome", carga(so_mei, A), cadastro())
    for rodada, aviso in ((sem_cadastro, "foi gerada sem o cadastro do CNPJ"),
                          (sem_fornecedor_com_nome, "nenhum fornecedor dela pode aparecer com nome")):
        das_paginas = paginas(rodada)
        fora = {nome for nome, conteudo in das_paginas.items() if [m for m in Leitor(conteudo).de("meta") if m.get("name") == "robots"]}
        assert fora == {"fornecedores.html"}
        assert [m for m in Leitor(das_paginas["fornecedores.html"]).de("meta") if m.get("name") == "robots"] == [
            {"name": "robots", "content": "noindex"}]
        assert das_paginas["fornecedores.html"].count('<meta name="robots" content="noindex">') == 1
        assert aviso in " ".join(das_paginas["fornecedores.html"].split())
        assert {"index.html", "metodologia.html", "material/500.html"} <= set(das_paginas) - fora
        assert not (rodada.site / "robots.txt").exists()


def test_toda_pagina_anuncia_o_feed(a_mais_b):
    for nome, conteudo in paginas(a_mais_b).items():
        raiz = "../" if "/" in nome else ""
        anuncio, = [m for m in Leitor(conteudo).de("link") if m["rel"] == "alternate"]
        assert anuncio == {"rel": "alternate", "type": "application/atom+xml", "title": "Observatório de Compras Públicas — Novos dados",
                           "href": f"{raiz}feed.xml"}
        rodape = conteudo[conteudo.index('<footer class="rodape">'):]
        assert f'<a href="{raiz}feed.xml">Avisos de novos dados</a>' in rodape and "leitor de RSS ou Atom" in rodape and "sem cadastro" in rodape


def test_novidades_em_baixar_dados_e_o_link_na_inicial(terceira):
    das_paginas = paginas(terceira)
    conteudo = das_paginas["dados.html"]
    secao = conteudo[conteudo.index('<h2 id="novidades">'):conteudo.index("</main>")]
    assert re.findall(r'<span id="novidade-([^"]+)">([0-9/]+)</span>', secao) == [
        (e["id"], site.data(e["atualizado_em"])) for e in entradas(terceira)]
    assert '<a href="feed.xml">feed Atom</a>' in secao and '<a href="dados/novidades.json">JSON</a>' in secao
    assert "34<small>−32 registros</small>" in secao and "66<small>+8 registros</small>" in secao
    assert '<a href="dados.html#novidades">O que mudou nesta carga</a>' in das_paginas["index.html"]


def test_botao_de_tema_troca_de_cor_sem_transicao():
    """Com o fundo em transição e o texto não, ele ficava claro sobre claro por um instante."""
    estilo = re.sub(r"/\*.*?\*/", "", (site.ESTATICOS / "estilo.css").read_text(encoding="utf-8"), flags=re.S)
    assert re.search(r"(?m)^button \{[^}]*color: var\(--texto\)", estilo) and "transition" not in estilo


# ---------- privacidade ----------

def test_arquivos_novos_entram_no_manifesto_e_na_varredura(a_mais_b):
    no_manifesto = {a["arquivo"]: a for a in ler(a_mais_b.site / "dados/manifesto.json")["arquivos"]}
    assert no_manifesto["dados/novidades.json"]["sha256"] == exportar.sha256(a_mais_b.site / "dados/novidades.json")
    assert a_mais_b.medidas["arquivos_varridos"] == sum(1 for a in a_mais_b.site.rglob("*") if a.is_file())
    assert (a_mais_b.anexos / "novidades.json").read_bytes() == (a_mais_b.site / "dados/novidades.json").read_bytes()


def test_nenhum_fornecedor_nas_novidades_nem_quem_tem_nome(a_mais_b):
    textos = [(a_mais_b.site / nome).read_text(encoding="utf-8") for nome in ("feed.xml", "dados/novidades.json")]
    segredos = (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, "DISTRIBUIDORA", "INDUSTRIA", ficticio.DISTRIBUIDORA,
                ficticio.INDUSTRIA)
    assert not [segredo for segredo in segredos if any(segredo in texto.upper() for texto in textos)]
    assert "fornecedor" not in "".join(textos).lower() and segredos_em(a_mais_b.site) == []


def test_pedido_de_retirada_nao_vira_novidade(tmp_path, so_a):
    pedidos = Retiradas(raizes=frozenset({ficticio.DISTRIBUIDORA[:8]}), registros=frozenset({31}), pedidos=2)
    rodada = publicar_rodada(tmp_path, carga(REGISTROS_DE_A, A, dia="2026-11-13"), cadastro(), pedidos=pedidos)
    assert entradas(rodada) == entradas(so_a) and (rodada.site / "feed.xml").read_bytes() == (so_a.site / "feed.xml").read_bytes()


@pytest.mark.parametrize("onde", ["feed.xml", "dados/novidades.json"])
@pytest.mark.parametrize("segredo", [ficticio.NOMES_SECRETOS["mei"], ficticio.MEI, site.cnpj(ficticio.SLU), ficticio.CPF])
def test_vazamento_nos_arquivos_novos_para_a_geracao(tmp_path, monkeypatch, onde, segredo):
    if onde == "feed.xml":
        original = site.feed_de_novidades
        monkeypatch.setattr(site, "feed_de_novidades", lambda *a: original(*a).replace("</feed>", f"<rights>{segredo}</rights></feed>"))
    else:
        montar = novidades.montar
        monkeypatch.setattr(novidades, "montar", lambda tratados: {**montar(tratados), "o_que_e": segredo})
    with pytest.raises(exportar.DadoPessoalNaSaida, match=re.escape(onde)) as erro:
        gerar.gerar(carga(REGISTROS_DE_A, A), cadastro(), tmp_path / "site")
    assert segredo not in str(erro.value) and list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("molde", [
    "<feed><title>{}</title></feed>", '<feed><link href="{}"/></feed>', "<feed><a/>{}</feed>", "<feed><!-- {} --></feed>",
    '<feed><content type="html">&lt;p&gt;{}&lt;/p&gt;</content></feed>', '<feed><content type="html">&lt;p title="{}"/&gt;</content></feed>'])
def test_varredura_le_o_xml_por_dentro(tmp_path, molde):
    """O nome com & sai escapado uma vez no XML e duas no conteúdo em HTML. Lido cru, ele não seria reconhecido."""
    nome = "FULANA & CICRANA SECRETAS"
    guarda = fornecedores.Guarda(nomes_mascarados=[nome])
    vezes = 2 if 'type="html"' in molde else 0 if "<!--" in molde else 1
    escrito = nome
    for _ in range(vezes):
        escrito = escrito.replace("&", "&amp;")
    (tmp_path / "feed.xml").write_text(molde.format(escrito), encoding="utf-8")
    with pytest.raises(exportar.DadoPessoalNaSaida, match="feed.xml"):
        exportar.varrer(tmp_path, guarda)
    (tmp_path / "feed.xml").write_text(molde.format("CLASSE DE EXEMPLO"), encoding="utf-8")
    assert exportar.varrer(tmp_path, guarda) == 1


def test_identificador_nunca_parece_documento():
    """Oito posições depois da data: não cabem os onze algarismos que parariam a varredura."""
    for n in range(300):
        identificador = entrada_de("2026-12-20", registros=n)["id"]
        assert fornecedores.Guarda().achado(f"tag:exemplo.org,2026:x/{identificador} {BASE}/dados.html#novidade-{identificador}") is None


# ---------- fluxo de publicação ----------

def test_duas_publicacoes_do_fluxo_somam_o_historico(runner, capsys):  # noqa: F811
    ambiente = {**PUBLICACAO, "URL_BASE": BASE}
    _rodar_o_job({**ambiente, "CLASSES": "7510"}, runner.pasta)
    (runner.pasta / "release").rename(runner.pasta / "release-anterior")
    for nome in ("coleta", "site"):
        shutil.rmtree(runner.pasta / nome)
    _rodar_o_job({**ambiente, "CLASSES": "8110", "TAG_RELEASE": "dados-2", "RELEASE_ANTERIOR": "dados-1"}, runner.pasta)
    capsys.readouterr()
    nova, antiga = json.loads((runner.pasta / "site" / "dados" / "novidades.json").read_text(encoding="utf-8"))["entradas"]
    assert ([c["classe"] for c in nova["classes_novas"]], nova["classes_mantidas"]) == ([B], [A])
    assert [c["classe"] for c in antiga["classes_novas"]] == [A]
    assert "ipca" in nova and nova["versao_anterior"]["delta_registros"] == 3
    raiz = ElementTree.fromstring((runner.pasta / "site" / "feed.xml").read_text(encoding="utf-8"))
    assert [e.text for e in raiz.iter(f"{ATOM}id")][0] == f"{BASE}/feed.xml" and len(raiz.findall(f"{ATOM}entry")) == 2
    assert publicar.RELEASE.name == "release" and (publicar.RELEASE / "novidades.json").is_file()
