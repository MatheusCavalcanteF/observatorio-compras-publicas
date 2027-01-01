"""Como o site é achado e compartilhado: descrição, prévia do link, mapa, página de endereço errado e dados estruturados. Sem rede."""
import json
import re
from xml.etree import ElementTree

import pytest

from observatorio import coletar, exportar, gerar, publicar, site
from tests import ficticio
from tests.test_observatorio_patamares import CAIXA, LARGA, ORGAO, UNIDADE, cadastro, carga, compras
from tests.test_observatorio_publicar import PUBLICACAO, _argumentos
from tests.test_observatorio_site import Leitor, conferir_politica, resumos

BASE = "https://exemplo.github.io/observatorio"
MAPA = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
CODIGO = "abcDEF0123456789_-abcDEF0123456789_-abcdefg"  # a forma do código que o Google entrega


def _gerar(pasta, registros=None, **opcoes):
    dados = (carga(registros), cadastro()) if registros else (ficticio.carga(), ficticio.cadastro())
    gerar.gerar(*dados, pasta, **opcoes)
    return pasta


def _paginas(pasta) -> dict[str, str]:
    return {caminho.relative_to(pasta).as_posix(): caminho.read_text(encoding="utf-8") for caminho in pasta.rglob("*.html")}


@pytest.fixture(scope="module")
def com_endereco(tmp_path_factory):
    return _gerar(tmp_path_factory.mktemp("com") / "site", url_base=f"{BASE}/")


@pytest.fixture(scope="module")
def sem_endereco(tmp_path_factory):
    return _gerar(tmp_path_factory.mktemp("sem") / "site")


@pytest.fixture(scope="module")
def com_avisos(tmp_path_factory):
    """Três códigos do mesmo material, um em dois patamares, um com faixa larga e um comum, cada um com página própria."""
    registros = compras(ORGAO, 1, UNIDADE + CAIXA, dataCompra="2026-03-01")
    registros += compras(ORGAO, 101, LARGA, codigoItemCatalogo=101) + compras(ORGAO, 201, UNIDADE, codigoItemCatalogo=102)
    registros += compras(ORGAO, 301, [0.0], codigoItemCatalogo=103)
    with pytest.MonkeyPatch.context() as troca:
        troca.setattr(site, "DETALHES_NA_PAGINA", 1)
        return _paginas(_gerar(tmp_path_factory.mktemp("avisos") / "site", registros, url_base=BASE))


def metas(conteudo: str) -> dict[str, str]:
    """O conteúdo de cada meta da página, pelo nome e pela propriedade."""
    return {m[chave]: m["content"] for m in Leitor(conteudo).de("meta") for chave in ("name", "property") if chave in m}


def descricao(conteudo: str) -> str:
    return metas(conteudo)["description"]


def fora_dos_buscadores(conteudo: str) -> bool:
    return metas(conteudo).get("robots") == "noindex"


# ---------- descrição ----------

def test_toda_pagina_dos_buscadores_tem_descricao_propria_e_as_outras_nenhuma(com_endereco, com_avisos):
    for paginas in (_paginas(com_endereco), com_avisos):
        descritas = {nome: descricao(conteudo) for nome, conteudo in paginas.items() if not fora_dos_buscadores(conteudo)}
        assert {"index.html", "material/500.html", "metodologia.html"} <= set(descritas) and [n for n in descritas if n.startswith("orgao/")]
        assert all(50 <= len(texto) <= 300 and texto.endswith(".") and "  " not in texto for texto in descritas.values()), descritas
        assert len(set(descritas.values())) == len(descritas)
        for nome in set(paginas) - set(descritas):
            assert not {"description", "og:title", "og:url"} & set(metas(paginas[nome])) and 'rel="canonical"' not in paginas[nome], nome


def test_descricao_diz_o_que_a_pagina_tem(com_avisos):
    assert descricao(com_avisos["material/500.html"]) == (
        "Quanto o poder público pagou por MATERIAL DE EXEMPLO: mediana e faixa de preços por código e unidade, em "
        "101 registros de preço de 01/2026 a 06/2026, com o link das compras recentes.")
    do_orgao = descricao(com_avisos[f"orgao/{ORGAO}.html"])
    assert do_orgao.startswith(f"UNIDADE {ORGAO} (BELÉM / PA): 101 registros de preço de 1 material, ") and "órgãos parecidos" in do_orgao


def test_descricao_da_combinacao_nao_resume_numa_mediana_o_que_a_pagina_diz_para_nao_resumir(com_avisos):
    """O resultado da busca é lido sem a página em volta: a mediana de um grupo com aviso sairia sem o aviso."""
    misturado, largo, normal, sem_preco = (
        descricao(next(conteudo for nome, conteudo in com_avisos.items() if nome.startswith(f"material/500-codigo-{codigo}-")))
        for codigo in (100, 101, 102, 103))
    assert "30 preços em torno de R$ 0,645 e 10 em torno de R$ 24,45" in misturado and "ediana" not in misturado
    assert "metade dos preços vai de R$ " in largo and "ediana" not in largo
    assert re.search(r"código 102, .*: mediana de R\$ 0,645 em 30 preços, metade deles de R\$ [\d,]+ a R\$ [\d,]+\.", normal)
    assert "nenhum preço comparável em 1 registro" in sem_preco


def test_texto_hostil_da_fonte_sai_escapado_na_descricao(com_endereco):
    conteudo = (com_endereco / "material" / "600.html").read_text(encoding="utf-8")
    assert ficticio.ATAQUE in descricao(conteudo) and ficticio.ATAQUE not in conteudo


# ---------- prévia do link ----------

def test_endereco_oficial_e_previa_so_com_o_endereco_do_site(com_endereco, sem_endereco):
    for nome, conteudo in _paginas(com_endereco).items():
        if fora_dos_buscadores(conteudo):
            continue
        esperado = f"{BASE}/" if nome == "index.html" else f"{BASE}/{nome}"
        oficial, = [link["href"] for link in Leitor(conteudo).de("link") if link["rel"] == "canonical"]
        das_metas = metas(conteudo)
        assert oficial == das_metas["og:url"] == esperado
        assert das_metas["og:image"] == f"{BASE}/cartao.png" and das_metas["twitter:card"] == "summary_large_image"
        titulo = re.search(r"<title>(.*?)</title>", conteudo)[1]
        assert f'<meta property="og:title" content="{titulo}">' in conteudo and das_metas["og:description"] == das_metas["description"]
        assert conteudo.count("<head>") == conteudo.count("</head>") == 1
    for nome, conteudo in _paginas(sem_endereco).items():
        assert not {"og:url", "og:image"} & set(metas(conteudo)) and 'rel="canonical"' not in conteudo, nome


def test_cartao_e_uma_imagem_do_tamanho_que_as_redes_pedem(com_endereco):
    bruto = (com_endereco / "cartao.png").read_bytes()
    assert bruto == (site.ESTATICOS / "cartao.png").read_bytes() and bruto.startswith(b"\x89PNG\r\n\x1a\n")
    assert (int.from_bytes(bruto[16:20]), int.from_bytes(bruto[20:24])) == (1200, 630)
    assert len(bruto) < 300_000  # acima disso o WhatsApp deixa a prévia sem imagem
    blocos, posicao = [], 8
    while posicao < len(bruto):
        blocos.append(bruto[posicao + 4:posicao + 8])
        posicao += 12 + int.from_bytes(bruto[posicao:posicao + 4])
    assert set(blocos) <= {b"IHDR", b"PLTE", b"IDAT", b"IEND"}  # nenhum texto, data nem programa de quem a fez


def test_imagem_so_passa_sem_leitura_no_topo_do_site(tmp_path):
    """A varredura lê todo arquivo como texto. A imagem do topo vem do repositório; em `dados/`, seria algo que ninguém conferiu."""
    guarda = exportar.tratar(ficticio.carga(), ficticio.cadastro()).fornecedores.guarda
    assert exportar.varrer(_gerar(tmp_path / "site"), guarda) == len(resumos(tmp_path / "site"))
    (tmp_path / "site" / "dados" / "x.png").write_bytes((site.ESTATICOS / "cartao.png").read_bytes())
    with pytest.raises(UnicodeDecodeError):
        exportar.varrer(tmp_path / "site", guarda)


# ---------- mapa do site ----------

def test_mapa_lista_toda_pagina_dos_buscadores_e_nenhuma_de_fornecedor(com_endereco, com_avisos):
    raiz = ElementTree.fromstring((com_endereco / "sitemap.xml").read_text(encoding="utf-8"))
    assert raiz.tag == f"{MAPA}urlset"
    enderecos = [e.text for e in raiz.iter(f"{MAPA}loc")]
    paginas = {nome for nome, conteudo in _paginas(com_endereco).items() if not fora_dos_buscadores(conteudo)}
    assert len(enderecos) == len(set(enderecos)) and set(enderecos) == {f"{BASE}/{'' if n == 'index.html' else n}" for n in paginas}
    assert not [e for e in enderecos if "fornecedor" in e or "404" in e] and enderecos[0] == f"{BASE}/"
    datas = {e.text for e in raiz.iter(f"{MAPA}lastmod")}
    assert len(list(raiz.iter(f"{MAPA}lastmod"))) == len(enderecos) and datas == {"2026-11-13"}


def test_mapa_traz_a_data_da_coleta_de_cada_material(tmp_path, monkeypatch):
    """A classe mantida de uma versão anterior não mudou, e o buscador não precisa voltar a ela."""
    ler = site._ler
    monkeypatch.setattr(site, "_ler", lambda caminho: {**ler(caminho), "coleta": "2026-10-02"} if caminho.name == "600.json" else ler(caminho))
    raiz = ElementTree.fromstring((_gerar(tmp_path / "s", url_base=BASE) / "sitemap.xml").read_text(encoding="utf-8"))
    datas = {url.find(f"{MAPA}loc").text: url.find(f"{MAPA}lastmod").text for url in raiz}
    assert datas[f"{BASE}/material/600.html"] == "2026-10-02" and datas[f"{BASE}/material/500.html"] == datas[f"{BASE}/"] == "2026-11-13"


def test_sem_o_endereco_do_site_nao_ha_mapa_nem_pagina_de_erro(sem_endereco, com_endereco):
    """Os dois precisam do endereço absoluto, e a troca da pasta conhece os dois arquivos."""
    nomes = {"sitemap.xml", "404.html"}
    assert gerar.ARQUIVOS_COM_ENDERECO == nomes
    assert not nomes & {a.name for a in sem_endereco.iterdir()} and nomes <= {a.name for a in com_endereco.iterdir()}


def test_site_com_endereco_e_trocado_pela_geracao_seguinte(tmp_path):
    saida = _gerar(tmp_path / "s", url_base=BASE)
    antes = resumos(saida)
    assert resumos(_gerar(saida, url_base=BASE)) == antes
    assert "404.html" not in resumos(_gerar(saida))


# ---------- endereço errado ----------

@pytest.mark.parametrize("base,raiz", [(BASE, "/observatorio/"), ("https://exemplo.org", "/"), ("https://exemplo.org/a/b", "/a/b/")])
def test_pagina_de_endereco_errado_funciona_em_qualquer_pasta(tmp_path, base, raiz):
    """O GitHub Pages devolve `404.html` no endereço que a pessoa pediu: um link relativo sairia da pasta errada."""
    saida = _gerar(tmp_path / "s", url_base=base)
    conteudo = (saida / "404.html").read_text(encoding="utf-8")
    leitor = Leitor(conteudo)
    conferir_politica("404.html", conteudo)
    destinos = [m[campo] for _, m in leitor.marcas for campo in ("href", "src") if campo in m]
    destinos = [destino for destino in destinos if destino != "#conteudo"]
    assert destinos and all(destino.startswith(raiz) and (saida / destino.removeprefix(raiz).partition("#")[0]).is_file() for destino in destinos)
    assert fora_dos_buscadores(conteudo) and "Página não encontrada" in conteudo
    assert {f"{raiz}index.html", f"{raiz}materiais.html", f"{raiz}orgaos.html"} <= set(destinos)


# ---------- dados estruturados ----------

def _conjunto(conteudo: str) -> dict:
    bloco, = re.findall(r'<script type="application/ld\+json">(.*?)</script>', conteudo, re.S)
    return json.loads(bloco)


def test_baixar_dados_descreve_o_conjunto_para_a_busca_de_dados(com_endereco, sem_endereco):
    conteudo = (com_endereco / "dados.html").read_text(encoding="utf-8")
    conjunto = _conjunto(conteudo)
    assert (conjunto["@context"], conjunto["@type"], conjunto["url"]) == ("https://schema.org", "Dataset", f"{BASE}/dados.html")
    assert 50 <= len(conjunto["description"]) <= 5000 and "ARTIGOS DE EXEMPLO" in conjunto["description"]
    manifesto = json.loads((com_endereco / "dados" / "manifesto.json").read_text(encoding="utf-8"))
    assert conjunto["temporalCoverage"] == "/".join(manifesto["periodo"]) and conjunto["dateModified"] == "2026-11-13"
    parquet = [a["arquivo"] for a in manifesto["arquivos"] if a["arquivo"].endswith(".parquet")]
    assert [d["contentUrl"] for d in conjunto["distribution"]] == [f"{BASE}/{nome}" for nome in parquet]
    # O conjunto sai dos buscadores junto com o endereço, e a licença não é dita porque a fonte não informa a versão dela.
    assert "license" not in conjunto and "ld+json" not in (sem_endereco / "dados.html").read_text(encoding="utf-8")
    assert [nome for nome, pagina in _paginas(com_endereco).items() if "ld+json" in pagina] == ["dados.html"]


def test_texto_hostil_nao_fecha_o_bloco_dos_dados_estruturados(com_endereco):
    conteudo = (com_endereco / "dados.html").read_text(encoding="utf-8")
    bloco = conteudo[conteudo.index('<script type="application/ld+json">') + 35:]
    assert "<" not in bloco[:bloco.index("</script>")]
    assert ficticio.ATAQUE_EM_ATRIBUTO in _conjunto(conteudo)["description"]  # o nome hostil de uma classe da carga


# ---------- verificação do dono do site ----------

def test_verificacao_do_google_so_na_inicial_e_so_se_pedida(tmp_path, com_endereco):
    paginas = _paginas(_gerar(tmp_path / "s", url_base=BASE, verificacao_google=CODIGO))
    assert [nome for nome, conteudo in paginas.items() if "google-site-verification" in conteudo] == ["index.html"]
    assert metas(paginas["index.html"])["google-site-verification"] == CODIGO
    sem = _paginas(com_endereco)
    assert {nome for nome in paginas if paginas[nome] != sem[nome]} == {"index.html"}


@pytest.mark.parametrize("valor", ["curto", CODIGO + "!", f'<meta name="google-site-verification" content="{CODIGO}">', CODIGO + "\n", "x" * 101, " " * 30])
def test_verificacao_fora_do_formato_e_recusada_sem_mostrar_o_valor(tmp_path, valor, capsys):
    with pytest.raises(ValueError, match="verificação") as erro:
        site.verificacao_valida(valor)
    assert valor not in str(erro.value)
    with pytest.raises(SystemExit):
        gerar.main(["--saida", str(tmp_path / "s"), "--verificacao-google", valor])
    with pytest.raises(publicar.ParametroInvalido, match="VERIFICACAO_GOOGLE") as erro:
        publicar.conferir({**PUBLICACAO, "VERIFICACAO_GOOGLE": valor})
    assert valor not in str(erro.value) and not (tmp_path / "s").exists()
    assert site.verificacao_valida(None) is site.verificacao_valida("") is None


def test_verificacao_e_opcional_no_fluxo_e_so_vai_para_a_geracao():
    sem, vazio = _argumentos(PUBLICACAO), _argumentos({**PUBLICACAO, "VERIFICACAO_GOOGLE": ""})
    com = _argumentos({**PUBLICACAO, "VERIFICACAO_GOOGLE": CODIGO})
    assert sem == vazio and "--verificacao-google" not in str(sem)
    (_, da_geracao), = com["gerar"]
    inicio = da_geracao.index("--verificacao-google")
    assert da_geracao[inicio + 1] == CODIGO and da_geracao[:inicio] + da_geracao[inicio + 2:] == sem["gerar"][0][1]
    assert {passo: com[passo] for passo in com if passo != "gerar"} == {passo: sem[passo] for passo in sem if passo != "gerar"}
    workflow = (coletar.RAIZ / ".github" / "workflows" / "publicar.yml").read_text(encoding="utf-8")
    assert "VERIFICACAO_GOOGLE: ${{ vars.VERIFICACAO_GOOGLE }}" in workflow
