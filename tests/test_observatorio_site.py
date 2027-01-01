"""Geração inteira com a carga fictícia: privacidade de ponta a ponta, páginas, links e troca da versão. Sem rede."""
import csv
import hashlib
import io
import json
import re
import socket
from html.parser import HTMLParser
from pathlib import Path

import pyarrow.parquet as pq
import pytest

from investigacao import estatistica, privacidade as p
from investigacao.m09_prova_de_conceito import DOMINIO_DA_COMPRA, rotulos_distintos
from observatorio import exportar, fornecedores, gerar, precos, site
from tests import ficticio
from tests.ficticio import registro
from tests.test_prova_de_conceito import palavras_com_prefixo

VAZIOS = {"meta", "link", "input", "br", "hr", "img"}
CANAL = "https://exemplo.org/avisos"
# As tabelas do site saem sem </th>, </td> e </tr>: a célula vai até a célula ou linha seguinte, ou até o fim do bloco.
FIM_DA_CELULA = r"(?=<t[hdr][ >]|</t(?:head|body)>)"
FIM_DA_LINHA = r"(?=<tr[ >]|</t(?:head|body)>)"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


@pytest.fixture(scope="module")
def geracao(tmp_path_factory):
    saida = tmp_path_factory.mktemp("site") / "fase1"
    return saida, gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida, canal=CANAL)


@pytest.fixture(scope="module")
def pasta(geracao) -> Path:
    return geracao[0]


@pytest.fixture(scope="module")
def paginas(pasta) -> dict[str, str]:
    return {caminho.relative_to(pasta).as_posix(): caminho.read_text(encoding="utf-8") for caminho in pasta.rglob("*.html")}


class Leitor(HTMLParser):
    """Marcações, atributos e texto de uma página; confere se tudo o que abre fecha.

    Só célula e linha de tabela podem ficar sem fechamento, e só onde o HTML5 as fecha sozinho.
    """

    def __init__(self, conteudo: str):
        super().__init__(convert_charrefs=True)
        self.marcas: list[tuple[str, dict]] = []
        self.texto: list[str] = []
        self.abertas: list[str] = []
        self.feed(conteudo)
        self.close()
        assert not self.abertas

    def _fechar_implicitas(self, *tags):
        for tag in tags:
            if self.abertas and self.abertas[-1] == tag:
                self.abertas.pop()

    def handle_starttag(self, tag, attrs):
        if tag in ("td", "th"):
            self._fechar_implicitas("td", "th")
            assert self.abertas and self.abertas[-1] == "tr"
        elif tag == "tr":
            self._fechar_implicitas("td", "th", "tr")
            assert self.abertas and self.abertas[-1] in ("thead", "tbody")
        self.marcas.append((tag, dict(attrs)))
        if tag not in VAZIOS:
            self.abertas.append(tag)

    def handle_startendtag(self, tag, attrs):
        self.marcas.append((tag, dict(attrs)))

    def handle_endtag(self, tag):
        if tag in ("thead", "tbody"):
            self._fechar_implicitas("td", "th", "tr")
        assert self.abertas and self.abertas.pop() == tag

    def handle_data(self, dados):
        self.texto.append(dados)

    def de(self, tag: str) -> list[dict]:
        return [atributos for nome, atributos in self.marcas if nome == tag]


def conteudo_de(caminho: Path) -> str:
    """O arquivo como texto; do Parquet, todos os valores e também os metadados."""
    if caminho.suffix != ".parquet":
        return ficticio.texto_do_arquivo(caminho)
    arquivo = pq.ParquetFile(caminho)
    return f"{arquivo.read().to_pylist()} {arquivo.metadata.metadata}"


# ---------- privacidade ----------

def test_nada_de_fornecedor_mascarado_em_nenhum_arquivo(pasta):
    """Não depende da `Guarda`: procura direto as palavras e os documentos inventados para a carga."""
    arquivos = [caminho for caminho in pasta.rglob("*") if caminho.is_file()]
    assert {caminho.suffix for caminho in arquivos} >= {".parquet", ".json", ".html", ".csv"}
    de_cnpj = [documento for documento in ficticio.DOCUMENTOS_SECRETOS if len(documento) == 14]
    pontuados = [site.cnpj(documento) for documento in de_cnpj] + [site.cnpj(documento)[:10] for documento in de_cnpj]
    segredos = [*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, *pontuados]
    for caminho in arquivos:
        texto = re.sub(r'"sha256":"[0-9a-f]{64}"', "", conteudo_de(caminho)).upper()
        achados = [segredo for segredo in segredos if segredo.upper() in texto]
        assert not achados, f"{caminho.relative_to(pasta).as_posix()}: {achados}"
        assert not caminho.suffix == ".parquet" or not any(s.encode() in caminho.read_bytes() for s in segredos)


def test_os_segredos_estavam_mesmo_na_carga():
    bruto = json.dumps(ficticio.registros(), ensure_ascii=False).upper()
    for segredo in ficticio.PALAVRAS_SECRETAS:
        assert segredo in bruto or segredo == "INVISIVEL"  # nome de sócio não entra nem na carga
    assert all(documento in bruto for documento in ficticio.DOCUMENTOS_SECRETOS)


def test_medidas_so_tem_contagem(geracao):
    texto = json.dumps(geracao[1], ensure_ascii=False).upper()
    assert not any(segredo in texto for segredo in ficticio.PALAVRAS_SECRETAS + ficticio.DOCUMENTOS_SECRETOS)
    assert "INDUSTRIA" not in texto and ficticio.DISTRIBUIDORA not in texto


def test_vazamento_para_a_geracao_antes_da_troca(tmp_path, monkeypatch):
    saida = tmp_path / "fase1"
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida)
    antes = resumos(saida)
    original = site.gerar_site

    def com_vazamento(pasta, fichas, canal):
        quantas = original(pasta, fichas, canal)
        (pasta / "extra.html").write_text(f"<p>{ficticio.NOMES_SECRETOS['mei']}</p>", encoding="utf-8")
        return quantas

    monkeypatch.setattr(site, "gerar_site", com_vazamento)
    with pytest.raises(exportar.DadoPessoalNaSaida, match="extra.html"):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida)
    assert resumos(saida) == antes and [caminho.name for caminho in tmp_path.iterdir()] == ["fase1"]


def test_quem_fornece_na_pagina_traz_fornecedores_distintos_e_parcela(paginas):
    texto = paginas["material/500.html"]
    lista = texto[texto.index("<h4>Quem fornece</h4>"):texto.index("<h4>Por estado</h4>")]
    linhas = re.findall(r'<th scope="row">(.*?)<td class="num">(.*?)<td class="num">(.*?)' + FIM_DA_CELULA, lista)
    # 54 preços: 3 pessoas jurídicas com nome e 13 fornecedores mascarados.
    assert linhas[0] == (f'<a href="../fornecedor/{ficticio.DISTRIBUIDORA}.html">CNPJ {site.cnpj(ficticio.DISTRIBUIDORA)}</a>', "34", "63,0%")
    assert linhas[1][0].startswith(f'<a href="../fornecedor/{ficticio.INDUSTRIA}.html">CNPJ ') and linhas[1][1] == "5"
    assert "O nome de cada empresa está na página dela" in lista
    assert linhas[3:] == [
        (f"{p.PESSOA_FISICA} (2)", "3", "5,6%"), (f"{p.MEI} (3)", "3", "5,6%"), (f"{p.UMA_PESSOA} (1)", "1", "1,9%"),
        (f"{p.SEM_CONFIRMACAO} (1)", "1", "1,9%"), (f"{p.ESTRANGEIRO} (3)", "3", "5,6%"),
        (f"{p.NAO_RECONHECIDO} (1)", "1", "1,9%"), (f"{p.NAO_IDENTIFICADO} (2)", "2", "3,7%")]
    assert "16 fornecedores diferentes em 54 preços" in lista


# ---------- segurança ----------

def test_paginas_sao_html_bem_formado_e_o_texto_da_fonte_so_aparece_escapado(paginas):
    for nome, conteudo in paginas.items():
        leitor = Leitor(conteudo)
        assert ficticio.ATAQUE not in conteudo and "<img" not in conteudo and "onerror=alert(1)>" not in conteudo, nome
        assert all(atributos.get("src") for atributos in leitor.de("script")), nome
    texto = "".join(Leitor(paginas["material/600.html"]).texto)
    assert f"MATERIAL {ficticio.ATAQUE}" in texto and f"ITEM {ficticio.ATAQUE}" in texto  # aparece, como texto
    assert ficticio.ATAQUE_EM_ATRIBUTO in texto and f"UN{ficticio.ATAQUE}".upper() in texto


def test_texto_hostil_nas_compras_e_na_razao_social(tmp_path):
    n = 4  # só a compra hostil e três comuns, para ela aparecer entre as recentes
    registros = [registro(chave) for chave in range(1, n)] + [r for r in ficticio.registros() if r["idItemCompra"] == 49]
    gerar.gerar(exportar.Carga([registros], "2026-11-13T00:00:00Z", "2026-11-13T00:00:00Z"), ficticio.cadastro(), tmp_path / "s")
    conteudo = (tmp_path / "s" / "material" / "500.html").read_text(encoding="utf-8")
    texto = "".join(Leitor(conteudo).texto)
    for original in (f"ORGAO {ficticio.ATAQUE_EM_ATRIBUTO}", ficticio.FORMULA):
        assert original in texto and original not in conteudo
    razao = f"FABRICA {ficticio.ATAQUE} S.A."  # só na página do fornecedor e na lista
    assert razao not in texto
    for nome in (f"fornecedor/{ficticio.HOSTIL}.html", "fornecedores.html"):
        conteudo = (tmp_path / "s" / nome).read_text(encoding="utf-8")
        assert razao in "".join(Leitor(conteudo).texto) and razao not in conteudo


def conferir_politica(nome: str, conteudo: str) -> None:
    """HTML bem formado, política de conteúdo e nenhum recurso de fora. Só a busca e os filtros leem arquivos, e por isso a página
    de uma combinação de código e unidade fica sem `connect-src`."""
    leitor = Leitor(conteudo)
    politica, = [m["content"] for m in leitor.de("meta") if m.get("http-equiv") == "Content-Security-Policy"]
    assert politica.startswith("default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self';")
    assert "unsafe" not in politica and "http" not in politica and "*" not in politica
    com_conexao = nome == "index.html" or re.fullmatch(r"material/[0-9]+\.html", nome) is not None
    assert ("connect-src 'self'" in politica) is com_conexao, nome
    for marca, atributos in leitor.marcas:
        assert "style" not in atributos and not [a for a in atributos if a.startswith("on")], (nome, marca)
        for campo in ("src", "href"):
            valor = atributos.get(campo)
            if valor is not None and marca != "a":
                assert not re.match(r"[a-z]+:|//", valor), (nome, valor)


def test_politica_de_conteudo_e_nenhum_recurso_de_fora(paginas):
    for nome, conteudo in paginas.items():
        conferir_politica(nome, conteudo)


def test_estaticos_nao_escrevem_html_nem_chamam_outro_endereco():
    for caminho in site.ESTATICOS.iterdir():
        texto = ficticio.texto_do_arquivo(caminho)
        assert not re.search(r"innerHTML|outerHTML|insertAdjacent|document\.write|eval\(|new Function|@import|url\(", texto), caminho.name
        assert not re.search(r"https?://(?!www\.w3\.org/2000/svg)", texto), caminho.name


def test_links_de_fora_sao_so_do_dominio_oficial_e_os_de_dentro_existem(paginas, pasta):
    oficiais = 0
    for nome, conteudo in paginas.items():
        for atributos in Leitor(conteudo).de("a"):
            destino = atributos["href"]
            if re.match(r"[a-z]+:|//", destino):
                if destino == CANAL:
                    assert nome == "metodologia.html"
                    continue
                if destino in site.FICHAS_DE_LICENCA.values():
                    assert nome == "metodologia.html"
                    assert atributos["rel"] == "noopener noreferrer"
                    continue
                assert re.fullmatch(rf"https://{re.escape(DOMINIO_DA_COMPRA)}/[^\s\"'<>]*[0-9]{{17}}", destino), (nome, destino)
                assert atributos["rel"] == "noopener noreferrer"
                oficiais += 1
                continue
            arquivo, _, parte = destino.partition("#")
            alvo = (pasta / nome).parent / arquivo if arquivo else pasta / nome
            assert alvo.is_file(), (nome, destino)
            if parte:
                assert f'id="{parte}"' in alvo.read_text(encoding="utf-8"), (nome, destino)
    # Os dois materiais, a página do órgão e as dos três fornecedores com nome.
    assert oficiais == exportar.COMPRAS_RECENTES + 3 + exportar.COMPRAS_RECENTES + (exportar.COMPRAS_RECENTES + 5 + 1)


def test_material_com_muitas_combinacoes_detalha_as_maiores_e_da_pagina_propria_a_todas(tmp_path, monkeypatch):
    """PNEU VEÍCULO AUTOMOTIVO tem 380 combinações em 31 mil registros, e com o detalhe de todas a página tinha 7 MB. As páginas de órgão e
    de fornecedor apontam para as âncoras, que precisam existir com ou sem o detalhe."""
    linhas = [registro(chave, codigoItemCatalogo=100 + chave % 4, quantidade=2.0) for chave in range(1, 40)]  # 9, 10, 10 e 10 registros
    linhas += [registro(chave, codigoItemCatalogo=102) for chave in range(40, 45)]
    carga = exportar.Carga(lotes=[linhas], coleta_inicio="2026-11-13T04:06:22Z", coleta_fim="2026-11-13T04:14:12Z",
                           totais_por_pdm={"500": 44}, totais_por_codigo={})
    paginas = {}
    for limite in (4, 2):  # no limite, a página é a de sempre
        monkeypatch.setattr(site, "DETALHES_NA_PAGINA", limite)
        saida = tmp_path / str(limite)
        gerar.gerar(carga, ficticio.cadastro(), saida, canal=CANAL)
        paginas[limite] = {a.relative_to(saida).as_posix(): a.read_text(encoding="utf-8") for a in saida.rglob("*.html")}
        for nome, conteudo in paginas[limite].items():
            for atributos in Leitor(conteudo).de("a"):
                arquivo, _, parte = atributos["href"].partition("#")
                if not re.match(r"[a-z]+:", arquivo):
                    alvo = ((saida / nome).parent / arquivo).resolve() if arquivo else saida / nome
                    assert alvo.is_file(), (nome, atributos["href"])
                    assert not parte or alvo.read_text(encoding="utf-8").count(f'id="{parte}"') == 1, (nome, atributos["href"])
    inteira, curta = (paginas[limite]["material/500.html"] for limite in (4, 2))
    todas, algumas = (re.findall(r'<details class="grupo" id="([^"]+)"', pagina) for pagina in (inteira, curta))
    assert len(todas) == 4 and "combinações com mais registros" not in inteira and not [n for n in paginas[4] if n.startswith("material/500-")]
    assert algumas == ["codigo-102-cx-50-un", "codigo-101-cx-50-un"]  # o maior e, no empate em 10, o que vem primeiro na página
    assert "As outras 2 têm página própria" in curta and "em 4 combinações de código e unidade" in " ".join(curta.split())
    # Todas têm página, também as que estão na principal: as maiores mudam a cada carga, e o endereço continua valendo.
    assert sorted(n for n in paginas[2] if n.startswith("material/500-")) == sorted(f"material/500-{a}.html" for a in todas)
    detalhe = {a: re.search(rf'<details class="grupo" id="{a}".*?</div></details>', inteira, re.S)[0] for a in todas}
    for ancora, esperado in detalhe.items():
        propria = paginas[2][f"material/500-{ancora}.html"]
        sem_numero = [re.sub(r'g\d+-|grupo-\d+|( open)(?=>)', "", re.sub(r'(?<=id=")[^"]*|(?<=labelledby=")[^"]*', "", x)) for x in (propria, esperado)]
        assert sem_numero[1][:-20] in sem_numero[0], ancora
    assert (tmp_path / "2/dados/pdm/500.json").read_bytes() == (tmp_path / "4/dados/pdm/500.json").read_bytes()
    for nome, conteudo in paginas[2].items():
        conferir_politica(nome, conteudo)


def _paginas_de_material(registros: list[dict], saida: Path) -> dict[str, str]:
    """As páginas de `material/` de uma carga pequena, pelo nome do arquivo."""
    gerar.gerar(exportar.Carga([registros], "2026-11-13T00:00:00Z", "2026-11-13T00:00:00Z"), ficticio.cadastro(), saida)
    return {caminho.name: caminho.read_text(encoding="utf-8") for caminho in (saida / "material").iterdir()}


def _titulos(conteudo: str) -> tuple[str, str]:
    return tuple(re.search(rf"<{marca}>(.*?)</{marca}>", conteudo, re.S)[1] for marca in ("title", "h1"))


def test_unidade_igual_ao_desempate_de_outra_tem_endereco_proprio(tmp_path, monkeypatch):
    """As unidades UN e UN/ dão a mesma âncora, e a de UN 2 é a delas com o "-2" do desempate."""
    monkeypatch.setattr(site, "DETALHES_NA_PAGINA", 1)
    registros = []
    for sigla, capacidade, quantos in (("UN", 0.0, 4), ("UN/", 0.0, 3), ("UN", 2.0, 2)):
        registros += [registro(len(registros) + n, siglaUnidadeFornecimento=sigla, capacidadeUnidadeFornecimento=capacidade,
                               siglaUnidadeMedida=None) for n in range(1, quantos + 1)]
    paginas = _paginas_de_material(registros, tmp_path / "s")
    principal = paginas.pop("500.html")
    ids = [atributos["id"] for _, atributos in Leitor(principal).marcas if (atributos.get("id") or "").startswith("codigo-")]
    assert len(ids) == len(set(ids)) == 3
    assert set(paginas) == {f"500-{identificador}.html" for identificador in ids}
    for nome, conteudo in paginas.items():
        conferir_politica(f"material/{nome}", conteudo)
    por_titulo = {_titulos(conteudo)[1]: nome for nome, conteudo in paginas.items()}
    do_titulo = "MATERIAL DE EXEMPLO: código 100, "
    assert set(por_titulo) == {f"{do_titulo}{unidade}" for unidade in ("UN", "UN/", "UN 2")}
    # Só a segunda com a mesma âncora ganha sufixo: as páginas de órgão e de fornecedor apontam para `ancora()`, sem desempate.
    for unidade in ("UN", "UN 2"):
        assert por_titulo[f"{do_titulo}{unidade}"] == f"500-{site.ancora(100, unidade)}.html"
    links = re.findall(r'<a id="[^"]+" href="([^"]+)">100, ([^<]+)</a>', principal)
    assert len(links) == 2 and all(por_titulo[f"{do_titulo}{unidade}"] == nome for nome, unidade in links)


def test_unidade_muito_longa_cabe_no_nome_do_arquivo(pasta, monkeypatch):
    """O sistema de arquivos aceita 255 bytes por nome, e a fonte não limita a sigla da unidade."""
    monkeypatch.setattr(site, "DETALHES_NA_PAGINA", 1)
    material = json.loads((pasta / "dados" / "pdm" / "500.json").read_text(encoding="utf-8"))
    codigo, unidades = material["codigos"][0], ["A" * 240, "A" * 240 + "B", "É/" * 120]
    material["pdm"] = "9999999999"
    material["codigos"] = [{**codigo, "codigo": 9999999999, "unidades": [{**codigo["unidades"][0], "unidade": u} for u in unidades]}]
    paginas = site.paginas_das_combinacoes(material)
    assert len(paginas) == 3 and all(len(nome.encode("utf-8")) <= 200 for nome in paginas)
    assert set(paginas) == {f"9999999999-{site.ancora(9999999999, unidade)}.html" for unidade in unidades}
    assert [_titulos(conteudo)[1].rsplit(", ", 1)[1] for conteudo in paginas.values()] == unidades


def test_unidade_muito_longa_nao_interrompe_a_geracao(tmp_path, monkeypatch):
    monkeypatch.setattr(site, "DETALHES_NA_PAGINA", 1)
    registros = [registro(chave, siglaUnidadeFornecimento=sigla, capacidadeUnidadeFornecimento=0.0, siglaUnidadeMedida=None)
                 for chave, sigla in ((1, "A" * 240), (2, "A" * 240 + "B"))]
    assert len(_paginas_de_material(registros, tmp_path / "s")) == 3


@pytest.mark.parametrize("unidade,esperada", [
    ("UN", "un"), ("CX 50 UN", "cx-50-un"), ("Galão 3,6 L", "galao-3-6-l"), ("/", "sem-unidade"), ("SEM UNIDADE", "sem-unidade"),
    ("A" * 120, "a" * 120), ("A" * 120 + "/", "a" * 120)])
def test_ancora_ate_o_limite_traz_a_unidade_inteira(unidade, esperada):
    assert site.ancora(100, unidade) == f"codigo-100-{esperada}"


def test_ancora_acima_do_limite_termina_com_o_resumo_da_unidade():
    """É um endereço publicado: se a conta mudar, os links de fora deixam de valer."""
    resumo = hashlib.sha256(("A" * 121).encode("utf-8")).hexdigest()[:12]
    assert site.ancora(100, "A" * 121) == f"codigo-100-{'a' * 107}-{resumo}"


def test_combinacao_de_material_sem_nome_usa_o_numero_dele(pasta, monkeypatch):
    monkeypatch.setattr(site, "DETALHES_NA_PAGINA", 0)
    material = json.loads((pasta / "dados" / "pdm" / "500.json").read_text(encoding="utf-8"))
    material["nome"] = None
    paginas = site.paginas_das_combinacoes(material)
    assert paginas
    for conteudo in paginas.values():
        titulo, cabecalho = _titulos(conteudo)
        assert cabecalho.startswith("Material 500: código 100, ") and titulo == f"{cabecalho} | {site.NOME}"


@pytest.mark.parametrize("link", [
    "javascript:alert(1)", "https://exemplo.com/?compra=07001405900422025", f"http://{DOMINIO_DA_COMPRA}/x",
    f"https://{DOMINIO_DA_COMPRA}.exemplo.com/x", f"https://{DOMINIO_DA_COMPRA}@exemplo.com/x", f"//{DOMINIO_DA_COMPRA}/x",
    f'https://{DOMINIO_DA_COMPRA}/"onclick="x', f"https://{DOMINIO_DA_COMPRA}/x\n", None, ""])
def test_link_adulterado_no_json_nao_chega_a_pagina(pasta, link):
    material = json.loads((pasta / "dados" / "pdm" / "600.json").read_text(encoding="utf-8"))
    for compra in material["codigos"][0]["unidades"][0]["compras_recentes"]:
        compra["link"] = link
    conteudo = site.pagina_do_material(material)
    assert conteudo.count("sem link") == 3
    assert not [a for a in Leitor(conteudo).de("a") if re.match(r"[a-z]+:|//", a["href"])]


@pytest.mark.parametrize("canal", ["http://exemplo.org", "javascript:alert(1)", "https://exemplo.org/\"x", "https://exemplo.org/ x",
                                   "mailto:alguem@exemplo.org", "", "https://exemplo.org/a\n", "https://exemplo.org/<b>"])
def test_canal_de_erro_so_aceita_https_simples(canal, tmp_path):
    with pytest.raises(ValueError):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), tmp_path / "s", canal=canal)
    with pytest.raises(ValueError):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), tmp_path / "s", canal_retirada=canal)
    assert not (tmp_path / "s").exists()


def test_csv_publicado_sem_formula(pasta):
    for caminho in (pasta / "dados" / "csv").iterdir():
        texto = caminho.read_bytes().decode("utf-8-sig")
        celulas = [celula for linha in csv.reader(io.StringIO(texto, newline=""), delimiter=";") for celula in linha]
        assert celulas and not [celula for celula in celulas if celula[:1] in tuple("=+-@\t\r")]


# ---------- conteúdo das páginas ----------

def test_todo_grafico_tem_nome_e_tabela_equivalente(paginas):
    graficos = 0
    for conteudo in paginas.values():
        for parte in conteudo.split("<svg")[1:]:
            graficos += 1
            assert 'role="img"' in parte[:200] and "aria-labelledby=" in parte[:200]
            depois = parte[parte.index("</svg>"):]
            tabela = depois.index('<details class="equivalente">')
            assert "<table>" in depois[tabela:tabela + 400]
            assert "<svg" not in depois[:tabela]
    # distribuição e evolução do único grupo com preços suficientes, e os três da página de qualidade
    assert graficos == 5


def test_tabela_da_distribuicao_soma_os_precos_do_grafico(paginas):
    conteudo = paginas["material/500.html"]
    tabela = conteudo[conteudo.index("Preços por faixa"):]
    linhas = re.findall(r'<td class="num">(\d+)<td class="num">(\d+)' + FIM_DA_LINHA, tabela[:tabela.index("</table>")])
    assert (sum(int(a) for a, _ in linhas), sum(int(b) for _, b in linhas)) == (51, 3)


def test_tabela_sai_sem_os_fechamentos_opcionais_e_com_as_mesmas_celulas():
    cabecalho = ["Órgão & UF", "Preços", "Marca"]
    linhas = [['<a href="x.html">A</a><small>1</small>', "10", "X &amp; Y"], ["B", "", "<b>Z</b>"], ["C", "30", ""]]
    tabela = site.tabela(cabecalho, linhas, 'Preços "por" órgão', (1,), "larga", (0, 2))
    assert not re.search(r"</t[hdr]\b", tabela)
    assert tabela.startswith('<div class="rolagem" role="region" tabindex="0" aria-label="Preços &quot;por&quot; órgão"><table class="larga">'
                             "<caption>Preços &quot;por&quot; órgão</caption><thead><tr><th ")
    assert tabela.endswith("</tbody></table></div>")
    for marca in ("<thead>", "</thead><tbody><tr>", "</tbody>", "</table>"):
        assert tabela.count(marca) == 1, marca
    classes = [' class="texto"', ' class="num"', ' class="texto"']
    esperadas = [[("th", ' scope="col"' + classe, site.e(nome)) for classe, nome in zip(classes, cabecalho)]]
    esperadas += [[("th", ' scope="row"' + classes[0], linha[0]), *(("td", *par) for par in zip(classes[1:], linha[1:]))] for linha in linhas]
    lidas = [re.findall(r"<(t[hd])\b([^>]*)>(.*?)(?=<t[hd]\b|$)", linha) for linha in re.findall(r"<tr>(.*?)" + FIM_DA_LINHA, tabela)]
    assert lidas == esperadas
    leitor = Leitor(tabela)
    assert [marca for marca, _ in leitor.marcas if marca in ("tr", "th", "td")] == ["tr", *["th"] * 3, *["tr", "th", "td", "td"] * 3]
    assert "".join(leitor.texto) == 'Preços "por" órgão' "Órgão & UFPreçosMarca" "A110X & Y" "BZ" "C30"


def test_nenhuma_pagina_traz_os_fechamentos_opcionais(paginas):
    assert sum(conteudo.count("<table") for conteudo in paginas.values()) > 10
    assert not [nome for nome, conteudo in paginas.items() if re.search(r"</t[hdr]\b", conteudo)]


def test_selos_levam_a_explicacao(tmp_path, monkeypatch):
    monkeypatch.setattr(exportar, "COMPRAS_RECENTES", 100)
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), tmp_path / "s")
    conteudo = (tmp_path / "s" / "material" / "500.html").read_text(encoding="utf-8")
    metodologia = (tmp_path / "s" / "metodologia.html").read_text(encoding="utf-8")
    for texto, destino, quantos in (("valor atípico", "valor-atipico", 3), ("unidade a conferir", "unidade-a-conferir", 2),
                                    ("maior desconto", "criterio", 1), ("critério não confirmado", "criterio", 1)):
        assert len(re.findall(rf'<a class="selo[^"]*" href="\.\./metodologia\.html#{destino}">{texto}</a>', conteudo)) == quantos
        assert f'id="{destino}"' in metodologia
    # O preço marcado continua na tabela, e os extremos do grupo são os marcados.
    assert "R$ 0,24" in conteudo and "R$ 9.000,00" in conteudo
    assert "R$ 0,24 e R$ 9.000,00" in conteudo


def test_metodologia_explica_o_multiplo_e_as_causas_na_ordem_da_leitura(paginas):
    texto = paginas["metodologia.html"]
    assert precos.MULTIPLO == 3 and "passa de 3 vezes a distância" in texto and "grupos com 20 preços ou mais" in texto
    posicoes = [texto.index(trecho) for trecho in ("a unidade do registro não é", "outro produto ou serviço", "o preço é real")]
    assert posicoes == sorted(posicoes)
    assert "continua nas contas e na tabela" in texto and "Não é uma conclusão" not in texto
    for ancora in ("fonte", "unidade", "criterio", "valor-atipico", "unidade-a-conferir", "fornecedores", "marca-omitida",
                   "conferencia", "licencas", "reportar"):
        assert texto.count(f'id="{ancora}"') == 1


def test_metodologia_diz_todos_os_motivos_da_marca_omitida(paginas):
    texto = paginas["metodologia.html"]
    secao = " ".join(texto[texto.index('<h3 id="marca-omitida">'):texto.index('<h2 id="conferencia">')].split())
    for motivo in ("11 dígitos ou mais", "CNPJ com letras de uma empresa que não aparece com nome", "documento ou a raiz do CNPJ de um fornecedor que fica sem nome",
                   "o nome de um fornecedor que fica sem nome", "uma palavra em comum com a razão social de quem vendeu e não é identificado",
                   "o nome do fornecedor foi retirado daquele registro a pedido, seja qual for a marca"):
        assert motivo in secao, motivo


def _secao_licencas(html: str) -> str:
    inicio = html.index('<h2 id="licencas">Fontes e licenças</h2>')
    fim = html.index('<h2 id="reportar">', inicio)
    return html[inicio:fim]


def test_metodologia_lista_apenas_as_licencas_das_fontes_usadas(tmp_path):
    from observatorio.fornecedores import SEM_CADASTRO
    from tests.test_observatorio_anp_no_site import serie as serie_da_anp
    from tests.test_observatorio_ipca import serie as serie_do_ipca

    prefixo = "https://dados.gov.br/dados/"

    def gerar_e_ler(nome: str, cadastro, **opcoes) -> str:
        gerar.gerar(ficticio.carga(), cadastro, tmp_path / nome, **opcoes)
        return (tmp_path / nome / "metodologia.html").read_text(encoding="utf-8")

    # 1) Só Compras.gov.br (--sem-cadastro, sem IPCA e sem ANP)
    so_compras = gerar_e_ler("so-compras", SEM_CADASTRO)
    Leitor(so_compras)
    secao = _secao_licencas(so_compras)
    links = Leitor(f"<section>{secao}</section>").de("a")
    assert [a["href"] for a in links] == [site.FICHAS_DE_LICENCA["compras"]]
    assert all(a["rel"] == "noopener noreferrer" and a["href"].startswith(prefixo) for a in links)
    assert "Compras.gov.br" in secao and "Creative Commons Attribution" in secao
    assert "29/12/2026" in secao and "3.0 ou 4.0" in secao and "processamentos próprios" in secao
    for ausente in ("CNPJ", "Receita Federal", "IBGE", "IPCA", "ANP", "Combustíveis"):
        assert ausente.lower() not in secao.lower(), ausente

    # 2) Compras.gov.br + CNPJ + IPCA (sem ANP)
    com_ipca = gerar_e_ler("com-ipca", ficticio.cadastro(), serie=serie_do_ipca())
    Leitor(com_ipca)
    secao = _secao_licencas(com_ipca)
    links = Leitor(f"<section>{secao}</section>").de("a")
    assert [a["href"] for a in links] == [site.FICHAS_DE_LICENCA["compras"], site.FICHAS_DE_LICENCA["cnpj"], site.FICHAS_DE_LICENCA["ipca"]]
    assert all(a["rel"] == "noopener noreferrer" and a["href"].startswith(prefixo) for a in links)
    assert "Cadastro do CNPJ (Receita Federal)" in secao and "cadastro bruto não é redistribuído" in secao
    assert "IPCA (IBGE" in secao and "Other (Public Domain)" in secao and "transformação calculada por este projeto" in secao
    assert "anp" not in secao.lower() and "combustíveis" not in secao.lower()

    # 3) Compras.gov.br + CNPJ + IPCA + ANP
    com_tudo = gerar_e_ler("com-tudo", ficticio.cadastro(), serie=serie_do_ipca(), anp=serie_da_anp())
    Leitor(com_tudo)
    secao = _secao_licencas(com_tudo)
    links = Leitor(f"<section>{secao}</section>").de("a")
    assert [a["href"] for a in links] == [
        site.FICHAS_DE_LICENCA["compras"], site.FICHAS_DE_LICENCA["cnpj"],
        site.FICHAS_DE_LICENCA["ipca"], site.FICHAS_DE_LICENCA["anp"]]
    assert all(a["rel"] == "noopener noreferrer" and a["href"].startswith(prefixo) for a in links)
    assert "Série Histórica de Preços de Combustíveis e de GLP (ANP)" in secao
    assert "medianas e os quartis por mês e UF são agregações calculadas por este projeto" in secao

    # 4) Múltiplas edições de cadastro (cadastro_do_cnpj=None, cadastros_do_cnpj preenchido) e casos vazios
    secao_multiplos = site._secao_de_licencas({"cadastro_do_cnpj": None, "cadastros_do_cnpj": ["2026-11", "2026-12"]})
    links_multiplos = Leitor(f"<section>{secao_multiplos}</section>").de("a")
    assert [a["href"] for a in links_multiplos] == [site.FICHAS_DE_LICENCA["compras"], site.FICHAS_DE_LICENCA["cnpj"]]
    assert all(a["rel"] == "noopener noreferrer" and a["href"].startswith(prefixo) for a in links_multiplos)
    for vazio in ({"cadastro_do_cnpj": None, "cadastros_do_cnpj": []}, {}):
        links_vazio = Leitor(f"<section>{site._secao_de_licencas(vazio)}</section>").de("a")
        assert [a["href"] for a in links_vazio] == [site.FICHAS_DE_LICENCA["compras"]]


def test_ordem_das_causas_e_a_da_medicao_13():
    causas = Path(precos.__file__).parent.parent / "investigacao" / "resultados" / "m13_causas_de_valor_atipico.csv"
    with causas.open(encoding="utf-8-sig", newline="") as arquivo:
        lidas = [linha["causa"] for linha in csv.DictReader(arquivo, delimiter=";")]
    contagem = {causa: lidas.count(causa) for causa in set(lidas)}
    assert len(lidas) == 56
    assert contagem["unidade"] > contagem["especificação"] > contagem["preço real"]


def test_inicial_diz_a_cobertura_e_a_data_da_coleta(paginas):
    for nome in ("index.html", "metodologia.html"):
        assert "Só entram materiais comprados pelo Compras.gov.br" in paginas[nome]
    assert "Última coleta concluída em <strong>13/11/2026</strong>" in paginas["index.html"]
    assert 'id="busca"' in paginas["index.html"] and "<noscript>" in paginas["index.html"]
    for nome, conteudo in paginas.items():
        assert "Última coleta: 13/11/2026" in conteudo and "Fonte: " in conteudo, nome
        assert 'lang="pt-BR"' in conteudo and "metodologia.html#reportar" in conteudo


def test_pagina_diz_quanto_da_fonte_foi_coletado(paginas):
    assert "usa 58 dos 900 registros que a fonte informa para o material" in " ".join(paginas["material/500.html"].split())
    assert "a coleta desta página foi feita por código" in " ".join(paginas["material/600.html"].split())


def test_canal_de_erro_aparece_ou_a_pagina_avisa_que_falta(paginas, pasta):
    assert f'href="{CANAL}"' in paginas["metodologia.html"]
    manifesto, conciliacao = (json.loads((pasta / "dados" / f"{n}.json").read_text(encoding="utf-8"))
                              for n in ("manifesto", "conciliacao"))
    assert "ainda não publicada" in site.pagina_da_metodologia(manifesto, conciliacao)


def test_canal_hibrido_separa_erro_publico_de_retirada_privada(pasta, tmp_path):
    issues = "https://github.com/exemplo/repo/issues"
    formulario = "https://exemplo.org/retirada"
    manifesto, conciliacao = (json.loads((pasta / "dados" / f"{n}.json").read_text(encoding="utf-8"))
                              for n in ("manifesto", "conciliacao"))
    hibrido = site.pagina_da_metodologia(manifesto, conciliacao, issues, formulario)
    assert f'href="{issues}"' in hibrido and f'href="{formulario}"' in hibrido
    assert "canal privado" in hibrido and "ainda não publicada" not in hibrido
    so_issues = site.pagina_da_metodologia(manifesto, conciliacao, issues)
    assert f'href="{issues}"' in so_issues and "formulário privado" in so_issues and "ainda não publicada" in so_issues
    so_retirada = site.pagina_da_metodologia(manifesto, conciliacao, None, formulario)
    assert f'href="{formulario}"' in so_retirada and "reportar erros" in so_retirada and "ainda não publicada" in so_retirada
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), tmp_path / "h", canal=issues, canal_retirada=formulario)
    html = (tmp_path / "h" / "metodologia.html").read_text(encoding="utf-8")
    assert f'href="{issues}"' in html and f'href="{formulario}"' in html and "ainda não publicada" not in html


def test_endereco_longo_do_formulario_nao_vira_texto_nem_estoura_a_tela(pasta):
    """O endereço de um formulário tem mais de 80 caracteres sem ponto de quebra: escrito por extenso, alargava a página no celular."""
    formulario = "https://formularios.exemplo.org/d/e/" + "x" * 60 + "/viewform"
    manifesto, conciliacao = (json.loads((pasta / "dados" / f"{n}.json").read_text(encoding="utf-8"))
                              for n in ("manifesto", "conciliacao"))
    for canal in ("https://github.com/exemplo/repo/issues", None):
        html = site.pagina_da_metodologia(manifesto, conciliacao, canal, formulario)
        texto = " ".join(re.sub(r"<[^>]+>", "", html).split())
        assert f'href="{formulario}"' in html
        assert "em canal privado, use este formulário, em formularios.exemplo.org." in texto and "x" * 60 not in texto
    estilo = (site.ESTATICOS / "estilo.css").read_text(encoding="utf-8")
    corpo = re.search(r"^body \{([^}]*)\}", estilo, re.M)[1]
    assert "overflow-wrap: break-word" in corpo


def test_responsavel_opcional_aparece_escapado_na_metodologia(pasta, tmp_path):
    manifesto, conciliacao = (json.loads((pasta / "dados" / f"{n}.json").read_text(encoding="utf-8"))
                              for n in ("manifesto", "conciliacao"))
    sem = site.pagina_da_metodologia(manifesto, conciliacao, CANAL)
    vazio = site.pagina_da_metodologia(manifesto, conciliacao, CANAL, responsavel="")
    assert sem == vazio and "Este site é mantido por" not in sem

    com = site.pagina_da_metodologia(manifesto, conciliacao, CANAL, responsavel="  Projeto Exemplo (contato)  ")
    Leitor(com)
    secao = com[com.index('<h2 id="reportar">'):]
    assert "<p>Este site é mantido por Projeto Exemplo (contato).</p>" in secao

    hostil = 'Equipe <script>alert(1)</script> & "Transparência"'
    escapado = site.pagina_da_metodologia(manifesto, conciliacao, CANAL, responsavel=hostil)
    Leitor(escapado)
    assert "<script>alert(1)</script>" not in escapado
    assert f"Este site é mantido por {hostil}." in "".join(Leitor(escapado).texto)

    gerar.gerar(ficticio.carga(), ficticio.cadastro(), tmp_path / "r", canal=CANAL, responsavel="Projeto Exemplo (contato)")
    html = (tmp_path / "r" / "metodologia.html").read_text(encoding="utf-8")
    assert "<p>Este site é mantido por Projeto Exemplo (contato).</p>" in html[html.index('<h2 id="reportar">'):]


@pytest.mark.parametrize("invalido", ["   ", "a\nb", "a\rb", "a\tb", "a\x00b", "a\x7fb", "x" * (site.MAXIMO_RESPONSAVEL + 1)])
def test_responsavel_invalido_e_recusado(invalido, tmp_path):
    with pytest.raises(ValueError) as erro:
        site.responsavel_valido(invalido)
    assert invalido not in str(erro.value)
    with pytest.raises(ValueError):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), tmp_path / "s", responsavel=invalido)
    assert not (tmp_path / "s").exists()


def test_responsavel_aceita_ate_o_limite_de_caracteres():
    limite = "a" * site.MAXIMO_RESPONSAVEL
    assert site.responsavel_valido(None) is None
    assert site.responsavel_valido("") is None
    assert site.responsavel_valido(f"  {limite}  ") == limite


def test_nenhuma_palavra_de_juizo_no_site_nem_no_codigo(paginas):
    fontes = {caminho.name: caminho.read_text(encoding="utf-8")
              for caminho in Path(site.__file__).parent.rglob("*") if caminho.suffix in {".py", ".js", ".css", ".svg"}}
    assert len(fontes) >= 10
    for nome, texto in {**paginas, **fontes}.items():
        assert not palavras_com_prefixo(texto), nome


@pytest.mark.parametrize("valor,texto", [
    (None, "sem preço"), (0.0, "R$ 0,00"), (-0.0, "R$ 0,00"), (0.5, "R$ 0,50"), (-0.5, "R$ -0,50"),
    (0.1234, "R$ 0,1234"), (0.00006, "R$ 0,00006"), (-0.00006, "R$ -0,00006"), (0.00001, "R$ 0,00001"),
    (0.00001234567, "R$ 0,000012"), (-1e-9, "R$ -1,00 × 10⁻⁹"), (12.0, "R$ 12,00"), (-12.0, "R$ -12,00"),
    (1234.5, "R$ 1.234,50")])
def test_preco_na_pagina(valor, texto):
    assert site.preco(valor) == texto


def test_estilo_marca_o_foco_de_todo_controle_e_tira_os_filtros_da_impressao():
    estilo = (site.ESTATICOS / "estilo.css").read_text(encoding="utf-8")
    foco = re.search(r"([^{}]*)\{\s*outline: 3px solid", estilo)[1]
    assert {seletor.strip() for seletor in foco.split(",")} == {
        *(f"{marca}:focus-visible" for marca in ("a", "button", "input", "select", "summary")), ".rolagem:focus-visible"}
    ocultos = re.search(r"@media print \{([^{}]*)\{\s*display: none;", estilo)[1]
    assert {seletor.strip() for seletor in ocultos.split(",")} == {".topo nav", ".topo button", ".busca", ".filtros", ".equivalente > summary"}


def test_preco_pequeno_com_casas_a_mais_e_rotulos_proximos():
    assert site.preco(0.00001234567, 1) == "R$ 0,0000123"
    assert site.preco(0.00001234567, 2) == "R$ 0,00001235"
    for par in (
        [0.00001, 0.00001000001],
        [0.00001, 0.00001 + 1e-15],
        [0.0000999999, 0.0001000001],
        [1.0, 1.00000000001],
        [1e-100, 1.00000000001e-100],
    ):
        rotulos = rotulos_distintos(par, site.preco)
        assert len(rotulos) == len(set(rotulos)) == 2
        assert all(not fornecedores._FORMA_DE_CPF.search(rotulo) for rotulo in rotulos), rotulos


@pytest.mark.parametrize("valor,texto", [
    (None, ""), (0, "0"), (0.0, "0"), (-0.0, "0"), (1, "1"), (1.0, "1"), (1000, "1.000"), (1000.0, "1.000"),
    (1.5, "1,5"), (-0.5, "-0,5"), (0.0005, "0,0005"), (0.123456, "0,123456"),
    (1 / 2048, "0,000488"), (-1 / 2048, "-0,000488"), (1e-11, "1,00 × 10⁻¹¹"), (-1e-11, "-1,00 × 10⁻¹¹")])
def test_numero_na_pagina(valor, texto):
    assert site.numero(valor) == texto


def test_geracao_completa_com_decimais_de_onze_casas_e_histograma_pequeno(tmp_path):
    registros = [
        registro(1, precoUnitario=0.00001234567, quantidade=10.0),
        registro(2, precoUnitario=0.000015, quantidade=1 / 2048),
        registro(3, precoUnitario=0.000018, quantidade=1e-11),
    ] + [
        registro(4 + i, precoUnitario=0.00001 + i * 0.0000005, quantidade=5.0)
        for i in range(21)
    ]
    carga = exportar.Carga([registros], "2026-11-13T00:00:00Z", "2026-11-13T00:00:00Z")
    saida = tmp_path / "site"
    medidas = gerar.gerar(carga, ficticio.cadastro(), saida)
    assert medidas["registros"] == 24 and medidas["conciliacao"]["fechou"] is True

    linhas_csv = {
        int(linha["registro"]): linha
        for linha in csv.DictReader(
            io.StringIO((saida / "dados" / "csv" / "500.csv").read_text(encoding="utf-8-sig"), newline=""),
            delimiter=";",
        )
    }
    assert linhas_csv[1]["preco_unitario"] == "0,00001234567"
    assert linhas_csv[2]["quantidade"] == "0,00048828125"
    assert linhas_csv[3]["quantidade"] == "0,00000000001"

    html = (saida / "material" / "500.html").read_text(encoding="utf-8")
    assert "R$ 0,000012" in html and "0,00001234567" not in html
    assert "0,000488" in html and "0,00048828125" not in html
    assert "1,00 × 10⁻¹¹" in html and "0,00000000001" not in html
    assert not re.search(r"R\$ 0,[0-9]{10,}", html)

    limites = estatistica.limites_das_faixas(0.00001, 0.00002, 20)
    rotulos = rotulos_distintos(limites, site.preco)
    assert len(rotulos) == len(set(rotulos)) == 21
    assert all(not re.search(r"0,[0-9]{10,}", rotulo) for rotulo in rotulos)
    assert all(not fornecedores._FORMA_DE_CPF.search(rotulo) for rotulo in rotulos)


def test_ancora_do_grupo_e_unica_mesmo_com_unidades_parecidas(tmp_path):
    registros = [registro(1, siglaUnidadeFornecimento="CX/A"), registro(2, siglaUnidadeFornecimento="CX-A")]
    gerar.gerar(exportar.Carga([registros], "2026-11-13T00:00:00Z", "2026-11-13T00:00:00Z"), ficticio.cadastro(), tmp_path / "s")
    leitor = Leitor((tmp_path / "s" / "material" / "500.html").read_text(encoding="utf-8"))
    grupos = [atributos["id"] for atributos in leitor.de("details") if atributos.get("class") == "grupo"]
    assert len(grupos) == len(set(grupos)) == 2


# ---------- geração ----------

def resumos(pasta: Path) -> dict[str, str]:
    return {caminho.relative_to(pasta).as_posix(): hashlib.sha256(caminho.read_bytes()).hexdigest()
            for caminho in sorted(pasta.rglob("*")) if caminho.is_file()}


def test_medidas_da_geracao(geracao):
    pasta, medidas = geracao
    assert (medidas["pdms"], medidas["codigos"], medidas["registros"], medidas["pdms_conciliados"]) == (2, 2, 61, 2)
    assert (medidas["precos_avaliados_pelas_regras"], medidas["valores_atipicos"], medidas["unidade_a_conferir"]) == (54, 3, 2)
    assert medidas["unidade_a_conferir_por_motivo"] == {precos.LOTE: 1, precos.PECA: 1}
    assert medidas["conciliacao"]["fechou"] is True and medidas["paginas_html"] == 13
    assert medidas["arquivos_varridos"] == len(resumos(pasta))
    assert medidas["bytes_do_site"] == sum(caminho.stat().st_size for caminho in pasta.rglob("*") if caminho.is_file())


def test_mesma_carga_gera_os_mesmos_bytes_e_a_ordem_dos_lotes_nao_muda_o_site(pasta, tmp_path):
    carga = ficticio.carga()
    gerar.gerar(carga, ficticio.cadastro(), tmp_path / "a", canal=CANAL)
    assert resumos(tmp_path / "a") == resumos(pasta)
    invertida = exportar.Carga([lote[::-1] for lote in carga.lotes[::-1]], carga.coleta_inicio, carga.coleta_fim,
                               carga.totais_por_pdm, carga.totais_por_codigo)
    gerar.gerar(invertida, ficticio.cadastro(), tmp_path / "b", canal=CANAL)
    assert resumos(tmp_path / "b") == resumos(pasta)


def test_teto_estourado_mantem_a_versao_anterior(tmp_path):
    saida = tmp_path / "fase1"
    with pytest.raises(exportar.SiteGrandeDemais):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida, teto=10_000)
    assert not list(tmp_path.iterdir())
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida)
    antes = resumos(saida)
    with pytest.raises(exportar.SiteGrandeDemais):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida, teto=10_000)
    assert resumos(saida) == antes and [caminho.name for caminho in tmp_path.iterdir()] == ["fase1"]


def test_nova_geracao_troca_a_anterior_inteira(tmp_path):
    saida = tmp_path / "fase1"
    gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida)
    so_um = exportar.Carga([[registro(1)]], "2026-12-01T00:00:00Z", "2026-12-01T00:00:00Z")
    gerar.gerar(so_um, ficticio.cadastro(), saida)
    assert [caminho.name for caminho in (saida / "material").iterdir()] == ["500.html"]
    assert [caminho.name for caminho in tmp_path.iterdir()] == ["fase1"]


def test_pasta_com_outros_arquivos_nao_e_apagada(tmp_path):
    saida = tmp_path / "fase1"
    saida.mkdir()
    (saida / "meu.txt").write_text("importante", encoding="utf-8")
    with pytest.raises(gerar.SaidaOcupada):
        gerar.gerar(ficticio.carga(), ficticio.cadastro(), saida)
    assert (saida / "meu.txt").read_text(encoding="utf-8") == "importante"


def test_troca_que_falha_devolve_a_versao_anterior(tmp_path, monkeypatch):
    saida, nova = tmp_path / "fase1", tmp_path / "nova"
    saida.mkdir()
    (saida / "a.txt").write_text("antiga", encoding="utf-8")
    original = Path.replace

    def falhar(origem, destino):
        if origem == nova:
            raise PermissionError("pasta em uso")
        return original(origem, destino)

    nova.mkdir()
    monkeypatch.setattr(Path, "replace", falhar)
    with pytest.raises(PermissionError):
        gerar._trocar(nova, saida)
    assert (saida / "a.txt").read_text(encoding="utf-8") == "antiga"


def test_sem_cruzamento_o_site_sai_sem_nenhum_nome(tmp_path):
    from observatorio.fornecedores import SEM_CADASTRO
    gerar.gerar(ficticio.carga(), SEM_CADASTRO, tmp_path / "s")
    for caminho in (tmp_path / "s").rglob("*"):
        if caminho.is_file():
            texto = conteudo_de(caminho).upper()
            assert "DISTRIBUIDORA MODELO" not in texto and ficticio.DISTRIBUIDORA not in texto, caminho.name


# ---------- gráficos ----------

_TEXTO_SVG = re.compile(r'<text(?: class="(\w+)")? x="([-\d.]+)" y="([-\d.]+)"(?: text-anchor="(\w+)")?>([^<]*)</text>')


def _largura_sans_12px(texto: str, forte: bool = False) -> float:
    """Estimativa conservadora para fontes sem serifa em 12 px (ex.: Arial/Segoe UI), com peso 600 em `forte`."""
    total = 0.0
    for letra in texto:
        if letra in " .,\xa0":
            total += 3.4
        elif letra == "/":
            total += 4.5
        elif letra in "⁻⁰¹²³⁴⁵⁶⁷⁸⁹":
            total += 5.5
        elif letra == "R":
            total += 8.7
        elif letra == "m":
            total += 10.0
        elif letra == "×":
            total += 7.2
        else:
            total += 6.8
    return total * (1.06 if forte else 1.0)


def _textos_do_svg(svg: str) -> list[tuple[str, float, float, str, str]]:
    return [(classe, float(x), float(y), ancora, texto) for classe, x, y, ancora, texto in _TEXTO_SVG.findall(svg)]


def _limites_do_texto(classe: str, x: float, ancora: str, texto: str) -> tuple[float, float]:
    largura = _largura_sans_12px(texto, forte=(classe == "forte"))
    inicio = x - {"end": largura, "middle": largura / 2}.get(ancora, 0.0)
    return inicio, inicio + largura


def _grupo_mensal(valores: list[float], com_ipca: bool = False, acaba_antes: bool = False) -> tuple[dict, str | None]:
    meses = [{"mes": f"2026-{indice:02d}", "precos": 10, "q1": valor * 0.95, "mediana": valor, "q3": valor * 1.05}
             for indice, valor in enumerate(valores, 1)]
    grupo: dict = {"por_mes": meses}
    if not com_ipca:
        return grupo, None
    corrigidos = [{**mes, "q1": mes["q1"] * 1.02, "mediana": mes["mediana"] * 1.02, "q3": mes["q3"] * 1.02}
                  for mes in (meses[:-1] if acaba_antes else meses)]
    grupo["corrigido"] = {"por_mes": corrigidos}
    return grupo, corrigidos[-1]["mes"]


@pytest.mark.parametrize("valores", [
    [10.0, 40.0, 70.0, 100.0],
    [1_000.0, 200_000.0, 500_000.0, 800_000.0],
])
def test_grafico_mensal_preserva_margem_padrao_para_precos_comuns(valores):
    grupo, referencia = _grupo_mensal(valores)
    grafico = site.grafico_da_evolucao(grupo, 1, referencia)
    eixo_x1 = re.search(r'<line class="eixo" x1="([-\d.]+)"', grafico)
    assert eixo_x1 is not None and eixo_x1.group(1) == "72"
    rotulos_y = [item for item in _textos_do_svg(grafico) if item[3] == "end" and item[2] <= site.BASE + 5]
    assert rotulos_y and all(x == 66.0 for _, x, _, _, _ in rotulos_y)


@pytest.mark.parametrize("valores", [
    [10_000_000.0, 10_000_000.0, 10_000_000.0, 10_000_000.0],
    [10_000_000.0, 25_000_000.0, 40_000_000.0, 50_000_000.0],
    [100_000_000.0, 100_000_000.0, 100_000_000.0, 100_000_000.0],
    [80_000_000.0, 90_000_000.0, 95_000_000.0, 100_000_000.0],
    [100_000_000.0, 400_000_000.0, 700_000_000.0, 999_999_999.99],
    [999_999_999.0, 999_999_999.0, 999_999_999.0, 999_999_999.0],
    [1e15, 1e15, 1e15, 1e15],
    [1e25, 1e25, 1e25, 1e25],
    [0.000012, 0.000012, 0.000012, 0.000012],
])
@pytest.mark.parametrize("com_ipca,acaba_antes", [(False, False), (True, False), (True, True)])
def test_grafico_mensal_acomoda_rotulos_longos_sem_cortar(valores, com_ipca, acaba_antes):
    grupo, referencia = _grupo_mensal(valores, com_ipca=com_ipca, acaba_antes=acaba_antes)
    grafico = site.grafico_da_evolucao(grupo, 1, referencia)
    textos = _textos_do_svg(grafico)
    assert textos
    for classe, x, _, ancora, texto in textos:
        inicio, termino = _limites_do_texto(classe, x, ancora, texto)
        assert inicio >= 0.0, f"Rótulo cortado à esquerda: {texto!r} inicia em {inicio:.1f}"
        assert termino <= site.LARGURA, f"Rótulo cortado à direita: {texto!r} termina em {termino:.1f}"

    esquerda = float(re.search(r'<line class="eixo" x1="([-\d.]+)"', grafico).group(1))
    mes_inicial = next(item for item in textos if item[4] == "01/2026")
    mes_final = next(item for item in textos if item[4] == "04/2026")
    fim = mes_final[1]
    assert mes_inicial[1] == esquerda and fim > esquerda
    _, fim_mes_inicial = _limites_do_texto(mes_inicial[0], mes_inicial[1], mes_inicial[3], mes_inicial[4])
    inicio_mes_final, _ = _limites_do_texto(mes_final[0], mes_final[1], mes_final[3], mes_final[4])
    assert inicio_mes_final - fim_mes_inicial >= 12.0, "Rótulos de mês no eixo X encostam ou se sobrepõem"

    rotulo_direito = next(item for item in textos if item[0] == "forte")
    assert rotulo_direito[1] >= fim + 8.0
    if acaba_antes:
        assert any(item[4] == "em 03/2026" and item[1] == rotulo_direito[1] for item in textos)

    pontos_x = [float(cx) for cx in re.findall(r'<circle class="ponto" cx="([-\d.]+)"', grafico)]
    assert pontos_x and all(esquerda - 0.1 <= cx <= fim + 0.1 for cx in pontos_x)


@pytest.mark.parametrize("contagem,espera_padrao", [(50, True), (10_000, False), (1_000_000, False)])
def test_grafico_da_distribuicao_acomoda_contagem_alta(contagem, espera_padrao):
    faixas = [[0, 0] for _ in range(10)]
    faixas[4] = [contagem, 0]
    grupo = {
        "resumo": {"precos": contagem, "mediana": 50.0, "q1": 25.0, "q3": 75.0, "minimo": 10.0, "maximo": 100.0},
        "distribuicao": {"eixo": [10.0, 100.0], "faixas": faixas, "abaixo": False, "acima": False},
        "valores_atipicos": 0,
    }
    grafico = site.grafico_da_distribuicao(grupo, 1)
    esquerda = float(re.search(r'<line class="eixo" x1="([-\d.]+)"', grafico).group(1))
    assert (esquerda == 36.0) is espera_padrao
    assert esquerda >= 36.0
    for classe, x, _, ancora, texto in _textos_do_svg(grafico):
        inicio, termino = _limites_do_texto(classe, x, ancora, texto)
        assert inicio >= 0.0, f"Rótulo cortado à esquerda na distribuição: {texto!r} inicia em {inicio:.1f}"
        assert termino <= site.LARGURA, f"Rótulo cortado à direita na distribuição: {texto!r} termina em {termino:.1f}"
