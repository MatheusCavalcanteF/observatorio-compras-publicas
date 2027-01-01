"""Geração inteira quando a fonte não traz nome de material, classe, item, unidade compradora ou órgão. Registros fictícios, sem rede."""
import csv
import io
import json
import re
import shutil
import socket
import subprocess
from pathlib import Path

import pytest

from observatorio import exportar, gerar, novidades, site
from tests import ficticio
from tests.ficticio import registro
from tests.test_observatorio_acervo import A, B, cadastro, carga, publicar
from tests.test_observatorio_site import FIM_DA_CELULA, Leitor, conferir_politica

UASG, VENDEDOR = "100001", ficticio.DISTRIBUIDORA
SEM_NOMES = dict.fromkeys(("nomePdm", "nomeClasse", "descricaoItem", "nomeUasg", "nomeOrgao"))
NULO_ESCRITO = re.compile(r"\b(?:None|null|undefined)\b")
LUGAR_VAZIO = re.compile(r"<(title|h1|h3|a|th|small|span)\b[^>]*>\s*</\1>|, ;|, </")


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def registros(sem_nome=()) -> list[dict]:
    """Três materiais de duas classes, comprados por uma unidade. `sem_nome` são as chaves dos registros sem nenhum dos nomes.

    Todos têm a mesma data, então a chave dá a ordem: 1, 26 e 31 são os primeiros registros de cada material.
    """
    comum = {"dataCompra": "2026-03-01", "codigoUasg": UASG, "nomeUasg": "UNIDADE CENTRAL", "nomeOrgao": "ORGAO CENTRAL"}
    areia = {"codigoItemCatalogo": 200, "codigoPdm": 600, "nomePdm": "AREIA", "codigoClasse": B, "nomeClasse": "MINERAIS"}
    zinco = {"codigoItemCatalogo": 300, "codigoPdm": 700, "nomePdm": "ZINCO", "codigoClasse": B, "nomeClasse": "MINERAIS"}
    linhas = [registro(chave, **comum) for chave in range(1, 25)] + [registro(25, codigoItemCatalogo=101, **comum)]
    linhas += [registro(chave, **comum, **areia) for chave in range(26, 31)] + [registro(chave, **comum, **zinco) for chave in range(31, 34)]
    return [{**linha, **SEM_NOMES} if linha["idItemCompra"] in sem_nome else linha for linha in linhas]


TODOS = range(1, 34)
SO_ZINCO_TEM_NOME = range(1, 31)
OS_PRIMEIROS = (1, 25, 26, 31)  # o 25 é o único do código 101: o nome do material só está nos registros do 100


def tratados(sem_nome=()) -> exportar.Tratados:
    return gerar.tratar(carga(registros(sem_nome), A, B), cadastro())


def gerar_em(pasta: Path, sem_nome=(), detalhes: int = site.DETALHES_NA_PAGINA) -> Path:
    with pytest.MonkeyPatch.context() as troca:
        troca.setattr(site, "DETALHES_NA_PAGINA", detalhes)
        gerar.gerar(carga(registros(sem_nome), A, B), cadastro(), pasta)
    return pasta


@pytest.fixture(scope="module")
def sem_nenhum(tmp_path_factory) -> Path:
    return gerar_em(tmp_path_factory.mktemp("nulos") / "s", TODOS)


@pytest.fixture(scope="module")
def sem_os_primeiros(tmp_path_factory) -> Path:
    return gerar_em(tmp_path_factory.mktemp("primeiros") / "s", OS_PRIMEIROS)


@pytest.fixture(scope="module")
def com_todos(tmp_path_factory) -> Path:
    return gerar_em(tmp_path_factory.mktemp("cheios") / "s")


def texto_de(pasta: Path, nome: str) -> str:
    return (pasta / nome).read_text(encoding="utf-8")


def dados(pasta: Path, nome: str):
    return json.loads(texto_de(pasta, f"dados/{nome}.json"))


def titulos(conteudo: str) -> tuple[str, str]:
    return tuple(re.search(rf"<{marca}>(.*?)</{marca}>", conteudo, re.S)[1] for marca in ("title", "h1"))


def conferir_paginas(pasta: Path) -> set[str]:
    """HTML bem formado, política de conteúdo, links de dentro que existem e nenhum lugar de nome vazio ou com o nulo escrito."""
    paginas = {caminho.relative_to(pasta).as_posix(): caminho.read_text(encoding="utf-8") for caminho in pasta.rglob("*.html")}
    for nome, conteudo in paginas.items():
        conferir_politica(nome, conteudo)
        leitor = Leitor(conteudo)
        visiveis = [*leitor.texto, *(valor or "" for _, atributos in leitor.marcas for valor in atributos.values())]
        assert not [texto for texto in visiveis if NULO_ESCRITO.search(texto)], nome
        vazio = LUGAR_VAZIO.search(conteudo)
        assert not vazio, (nome, conteudo[max(vazio.start() - 80, 0):vazio.end()])
        for atributos in leitor.de("a"):
            arquivo, _, parte = atributos["href"].partition("#")
            if not re.match(r"[a-z]+:", arquivo):
                alvo = (pasta / nome).parent / arquivo if arquivo else pasta / nome
                assert alvo.is_file() and (not parte or f'id="{parte}"' in alvo.read_text(encoding="utf-8")), (nome, atributos["href"])
    return set(paginas)


# ---------- a geração inteira ----------

@pytest.mark.parametrize("sem_nome", [TODOS, SO_ZINCO_TEM_NOME, OS_PRIMEIROS], ids=["todos", "quase-todos", "primeiros"])
@pytest.mark.parametrize("detalhes", [site.DETALHES_NA_PAGINA, 0], ids=["uma-pagina", "pagina-por-combinacao"])
def test_a_geracao_termina_e_nenhum_arquivo_escreve_o_nulo(tmp_path, sem_nome, detalhes):
    pasta = gerar_em(tmp_path / "s", sem_nome, detalhes)
    paginas = conferir_paginas(pasta)
    assert {"material/500.html", f"orgao/{UASG}.html", f"fornecedor/{VENDEDOR}.html"} <= paginas
    assert (f"material/500-{site.ancora(101, 'CX 50 UN')}.html" in paginas) is (detalhes == 0)
    for caminho in [pasta / "feed.xml", *pasta.rglob("*.csv")]:
        assert not NULO_ESCRITO.search(caminho.read_text(encoding="utf-8-sig")), caminho.name
    for caminho in (pasta / "dados").rglob("*.json"):  # nos dados, a falta é o null do JSON, nunca um texto
        assert not re.search(r'\bNone\b|"null"|"Material \d|"Classe \d|"UASG \d', caminho.read_text(encoding="utf-8")), caminho.name


# ---------- nenhum registro tem nome ----------

def test_o_codigo_fica_no_lugar_do_nome_que_a_fonte_nao_traz(sem_nenhum):
    assert titulos(texto_de(sem_nenhum, "material/500.html")) == (f"Material 500: preços pagos | {site.NOME}", "Material 500")
    assert titulos(texto_de(sem_nenhum, f"orgao/{UASG}.html")) == (f"UASG {UASG}: compras e preços | {site.NOME}", f"UASG {UASG}")
    assert f"Classe {A}; material (PDM) 500." in texto_de(sem_nenhum, "material/500.html")
    for nome in ("index.html", "materiais.html"):
        assert re.search(rf'<a href="material/500\.html">Material 500</a><td class="texto">Classe {A}{FIM_DA_CELULA}', texto_de(sem_nenhum, nome))
    for nome in (f"orgao/{UASG}.html", f"fornecedor/{VENDEDOR}.html"):  # na tabela de preços e na de compras recentes
        conteudo = texto_de(sem_nenhum, nome)
        assert '#codigo-100-cx-50-un">Material 500</a>' in conteudo and 'href="../material/600.html">Material 600</a>' in conteudo
    for nome, raiz in (("orgaos.html", ""), ("qualidade.html", ""), (f"fornecedor/{VENDEDOR}.html", "../")):
        assert f'<a href="{raiz}orgao/{UASG}.html">UASG {UASG}</a>' in texto_de(sem_nenhum, nome), nome
    assert re.search(rf'<th scope="row" class="texto">{A}{FIM_DA_CELULA}', texto_de(sem_nenhum, "dados.html"))


def test_o_feed_diz_a_classe_so_pelo_codigo(sem_nenhum):
    feed = texto_de(sem_nenhum, "feed.xml")
    assert f"Nova: classe {A}, 25 registros de 1 material." in feed and f"Nova: classe {B}, 8 registros de 2 materiais." in feed


def test_material_sem_nome_vai_para_o_fim_da_lista(tmp_path):
    pasta = gerar_em(tmp_path / "s", SO_ZINCO_TEM_NOME)
    assert re.findall(r'<a href="material/(\d+)\.html">', texto_de(pasta, "materiais.html")) == ["700", "500", "600"]


def test_os_dados_guardam_a_falta_do_nome(sem_nenhum):
    assert {(m["nome"], m["nome_da_classe"]) for m in dados(sem_nenhum, "indice")["materiais"]} == {(None, None)}
    material, orgao = dados(sem_nenhum, "pdm/500"), ficticio.ficha(tratados(TODOS), "orgao", UASG)
    assert (material["nome"], material["nome_da_classe"], material["codigos"][0]["descricao"], orgao["nome"]) == (None,) * 4


# ---------- só o primeiro registro está sem nome ----------

def test_o_nome_de_outro_registro_do_mesmo_codigo_e_aproveitado(sem_os_primeiros, com_todos):
    """O que não mostra registro a registro sai igual ao da carga em que todos têm nome, até o último byte."""
    for nome in ("indice", "novidades", "qualidade", "orgaos", "fornecedores"):
        assert texto_de(sem_os_primeiros, f"dados/{nome}.json") == texto_de(com_todos, f"dados/{nome}.json"), nome
    for nome in ("index.html", "materiais.html", "orgaos.html", "qualidade.html", "feed.xml"):
        assert texto_de(sem_os_primeiros, nome) == texto_de(com_todos, nome), nome
    for pdm in ("500", "600", "700"):
        material, completo = dados(sem_os_primeiros, f"pdm/{pdm}"), dados(com_todos, f"pdm/{pdm}")
        assert (material["nome"], material["nome_da_classe"]) == (completo["nome"], completo["nome_da_classe"])
        assert material["codigos"][0]["descricao"] == "ITEM DE EXEMPLO"
        assert titulos(texto_de(sem_os_primeiros, f"material/{pdm}.html")) == titulos(texto_de(com_todos, f"material/{pdm}.html"))


def test_material_usa_o_nome_que_a_classe_tem_em_outro_material(tmp_path):
    pasta = gerar_em(tmp_path / "s", range(26, 31))
    assert dados(pasta, "pdm/600")["nome_da_classe"] == "MINERAIS" and dados(pasta, "pdm/600")["nome"] is None


def test_orgao_e_fornecedor_usam_o_nome_que_o_material_tem_em_outro_codigo():
    """O único registro do código 101 não traz o nome do material, que está nos do código 100."""
    for tipo, quem, lista in (("orgao", UASG, "comparacoes"), ("fornecedor", VENDEDOR, "itens")):
        resumo, completo = (ficticio.ficha(tratados(sem_nome), tipo, quem) for sem_nome in (OS_PRIMEIROS, ()))
        assert resumo[lista] == completo[lista]
        assert [c["material"] for c in resumo["compras_recentes"]] == [c["material"] for c in completo["compras_recentes"]]
        assert any(c["codigo"] == 101 for c in resumo["compras_recentes"])


def test_o_csv_continua_com_o_que_cada_registro_traz(sem_os_primeiros):
    texto = (sem_os_primeiros / "dados" / "csv" / "500.csv").read_text(encoding="utf-8-sig")
    linhas = {linha["registro"]: linha for linha in csv.DictReader(io.StringIO(texto, newline=""), delimiter=";")}
    assert [(linhas[chave]["descricao"], linhas[chave]["orgao"]) for chave in ("1", "2")] == [("", ""), ("ITEM DE EXEMPLO", "UNIDADE CENTRAL")]


@pytest.mark.parametrize("sem_nome", [1, 25])
def test_o_manifesto_traz_o_nome_da_classe_se_algum_registro_o_traz(tmp_path, sem_nome):
    """O 25 é o último registro da classe."""
    arquivos = dados(gerar_em(tmp_path / "s", (sem_nome,)), "manifesto")["arquivos"]
    assert {a["classe"]: a["nome_da_classe"] for a in arquivos if "classe" in a} == {A: "ARTIGOS DE EXEMPLO", B: "MINERAIS"}


def test_resumo_das_novidades_usa_o_primeiro_nome_preenchido_da_classe():
    linhas = [{"classe": A, "pdm": "500", "nome_da_classe": nome} for nome in (None, "PRIMEIRO", "SEGUNDO", None)]
    assert novidades.resumir(linhas)["classes"][A] == {"nome": "PRIMEIRO", "registros": 4, "materiais": 1}


# ---------- classe mantida de uma versão anterior ----------

def test_classe_mantida_sem_nome(tmp_path):
    """A versão anterior guarda a falta do nome, e a rodada seguinte mostra a tabela de classes."""
    todos = registros(range(1, 26))
    base = publicar(tmp_path / "a", carga([r for r in todos if r["codigoClasse"] == A], A), cadastro())
    rodada = publicar(tmp_path / "ab", carga([r for r in todos if r["codigoClasse"] == B], B, dia="2026-12-20"), cadastro("2026-12"), base.anexos)
    conferir_paginas(rodada.site)
    classes = texto_de(rodada.site, "dados.html").split('<h2 id="classes">')[1].split("</table>")[0]
    assert re.findall(r'<th scope="row" class="texto">(.*?)' + FIM_DA_CELULA, classes) == [str(A), f"{B}, MINERAIS"]
    assert not NULO_ESCRITO.search(texto_de(rodada.site, "feed.xml"))


# ---------- busca no navegador ----------

PAGINA_DE_MENTIRA = """
function elemento() {
  return {filhos: [], value: "", textContent: "", addEventListener() {}, append(...f) { this.filhos.push(...f); },
          replaceChildren() { this.filhos = []; }};
}
const pecas = {busca: elemento(), achados: elemento(), situacao: elemento(), "caixa-de-busca": elemento()};
globalThis.document = {getElementById: nome => pecas[nome], createElement: elemento};
globalThis.location = {search: "?q=" + encodeURIComponent(DIGITADO), pathname: "/"};
globalThis.history = {replaceState() {}};
globalThis.fetch = async () => ({ok: true, json: async () => ({materiais: MATERIAIS})});
"""
MOSTRAR_ACHADOS = """
setTimeout(() => console.log(JSON.stringify({situacao: pecas.situacao.textContent,
  achados: pecas.achados.filhos.map(li => li.filhos[0].filhos.map(f => f.textContent))})), 20);
"""

# O endereço é um URL de verdade: o que `replaceState` recebe é resolvido como no navegador. A espera da digitação não conta.
ENDERECO_DE_MENTIRA = """
const trocas = [];
let digitar = null;
globalThis.location = new URL(ENDERECO);
globalThis.history = {replaceState(_, __, novo) { trocas.push(novo); globalThis.location = new URL(novo, location); }};
globalThis.setTimeout = f => { f(); return 1; };
globalThis.clearTimeout = () => {};
pecas.busca.addEventListener = (_, f) => { digitar = f; };
"""
DIGITAR_E_MOSTRAR = """
(async () => {
  const passos = [];
  const anotar = async () => {
    await new Promise(setImmediate);
    passos.push([location.pathname + location.search + location.hash, trocas.length]);
  };
  await anotar();
  for (const texto of DIGITADOS) { pecas.busca.value = texto; digitar(); await anotar(); }
  console.log(JSON.stringify(passos));
})();
"""


def buscar(digitado: str, materiais: list[dict]) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("O teste do código do navegador exige Node")
    js = f"const DIGITADO = {json.dumps(digitado)}, MATERIAIS = {json.dumps(materiais)};\n{PAGINA_DE_MENTIRA}{MOSTRAR_ACHADOS}"
    js += (site.ESTATICOS / "busca.js").read_text(encoding="utf-8")
    return json.loads(subprocess.run([node, "-"], input=js, encoding="utf-8", capture_output=True, check=True).stdout)


def enderecos_ao_digitar(script: str, pagina: str, endereco: str, digitados: list[str]) -> list[list]:
    """O endereço e quantas vezes ele já foi trocado, ao abrir a página e depois de cada texto digitado. `pagina` monta `pecas`."""
    node = shutil.which("node")
    if not node:
        pytest.skip("O teste do código do navegador exige Node")
    js = f"const ENDERECO = {json.dumps('https://exemplo.test' + endereco)}, DIGITADOS = {json.dumps(digitados)};\n{pagina}{ENDERECO_DE_MENTIRA}"
    js += (site.ESTATICOS / script).read_text(encoding="utf-8") + DIGITAR_E_MOSTRAR
    return json.loads(subprocess.run([node, "-"], input=js, encoding="utf-8", capture_output=True, check=True).stdout)


# O começo de `indice.json` numa carga em que só o zinco tem nome.
DO_INDICE = [{"pdm": "500", "nome": None, "classe": A, "nome_da_classe": None, "registros": 25, "codigos": [100, 101]},
             {"pdm": "700", "nome": "ZINCO", "classe": B, "nome_da_classe": "MINERAIS", "registros": 3, "codigos": [300]}]


def test_busca_mostra_o_codigo_de_quem_nao_tem_nome():
    achado = {"situacao": "1 material", "achados": [["Material 500", f"Classe {A}, 25 registros"]]}
    assert [buscar(digitado, DO_INDICE) for digitado in ("500", "101", "material 500")] == [achado] * 3
    assert buscar("zinco", DO_INDICE)["achados"] == [["ZINCO", "MINERAIS, 3 registros"]]


def test_busca_nao_acha_o_nulo_como_palavra():
    assert buscar("null", DO_INDICE)["achados"] == []


@pytest.mark.parametrize("endereco, digitados, esperado", [
    ("/index.html#conteudo", [], [["/index.html#conteudo", 0]]),
    ("/index.html", ["  "], [["/index.html", 0]] * 2),
    ("/index.html#conteudo", ["zinco", ""], [["/index.html#conteudo", 0], ["/index.html?q=zinco#conteudo", 1], ["/index.html#conteudo", 2]]),
    ("/index.html?q=zinco#conteudo", [""], [["/index.html?q=zinco#conteudo", 1], ["/index.html#conteudo", 2]]),
    ("/index.html", ["zinco", ""], [["/index.html", 0], ["/index.html?q=zinco", 1], ["/index.html", 2]]),
])
def test_busca_preserva_a_ancora_do_endereco(endereco, digitados, esperado):
    pagina = f"const DIGITADO = '', MATERIAIS = {json.dumps(DO_INDICE)};\n{PAGINA_DE_MENTIRA}"
    assert enderecos_ao_digitar("busca.js", pagina, endereco, digitados) == esperado
