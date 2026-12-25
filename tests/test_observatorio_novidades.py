"""O que fica fora dos buscadores e a troca de tema. Fictício e sem rede."""
import re

import pytest

from observatorio import site
from tests.test_observatorio_acervo import A, B, REGISTROS_DE_A, REGISTROS_DE_B, cadastro, carga
from tests.test_observatorio_acervo import publicar as publicar_rodada
from tests.test_observatorio_site import Leitor


@pytest.fixture(scope="module")
def tudo(tmp_path_factory):
    return publicar_rodada(tmp_path_factory.mktemp("tudo"), carga(REGISTROS_DE_A + REGISTROS_DE_B, A, B), cadastro())


def paginas(rodada) -> dict[str, str]:
    return {a.relative_to(rodada.site).as_posix(): a.read_text(encoding="utf-8") for a in rodada.site.rglob("*.html")}


def test_so_a_pagina_de_cada_fornecedor_fica_fora_dos_buscadores(tudo):
    fora = {nome for nome, conteudo in paginas(tudo).items() if [m for m in Leitor(conteudo).de("meta") if m.get("name") == "robots"]}
    de_fornecedor = {nome for nome in paginas(tudo) if nome.startswith("fornecedor/")}
    assert fora == de_fornecedor and len(fora) == 3
    for nome in fora:
        assert paginas(tudo)[nome].count('<meta name="robots" content="noindex">') == 1
    assert {"index.html", "fornecedores.html", "material/500.html", "orgao/070014.html", "dados.html",
            "metodologia.html"} <= set(paginas(tudo)) - fora
    assert "pedem para não aparecer em resultados de busca" in " ".join(paginas(tudo)["metodologia.html"].split())


def test_botao_de_tema_troca_de_cor_sem_transicao():
    """Com o fundo em transição e o texto não, ele ficava claro sobre claro por um instante."""
    estilo = re.sub(r"/\*.*?\*/", "", (site.ESTATICOS / "estilo.css").read_text(encoding="utf-8"), flags=re.S)
    assert re.search(r"(?m)^button \{[^}]*color: var\(--texto\)", estilo) and "transition" not in estilo
