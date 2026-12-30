"""A página da prova de conceito com registros fictícios e texto hostil. Sem rede e sem cache."""
import csv
import hashlib
import io
import re

import pytest

from investigacao import estatistica
from investigacao import m09_prova_de_conceito as prova
from investigacao.m05_precos import CriterioDesconhecido
from observatorio import site

ATAQUE = '<script>alert("x")</script>'

# Palavras de juízo que o projeto nunca usa, nem no código. O teste guarda só o tamanho e o SHA-256 do
# prefixo de cada uma, em minúsculas, para procurá-las na página sem escrevê-las aqui.
PREFIXOS_DE_JUIZO = {
    (10, "e6fed7629f4209eb6bb71451add7e5aa9216572d17607426ccc30b5d761004bd"),
    (9, "55018455fd10b832a3e5349a79c428898537fcc45f6e49588347eca84bc4f6a6"),
    (7, "fe4c87950b5b80a549371ec5177a7166cc41bb792345734fd5a64cd198124971"),
    (5, "f02b95ed0b00ce45335979782615d60879b99e788fa3b7b8fca1599589b88846"),
    (5, "7650fc0f291a2a6029a43f3d6b486e3ca30ce7573fe1269556506174182c4b27"),
}


def palavras_com_prefixo(texto: str, prefixos=PREFIXOS_DE_JUIZO) -> list[str]:
    """Palavras do texto que começam por um dos prefixos dados como (tamanho, SHA-256)."""
    return [palavra for palavra in re.findall(r"\w+", texto.lower()) for tamanho, digest in prefixos
            if len(palavra) >= tamanho and hashlib.sha256(palavra[:tamanho].encode("utf-8")).hexdigest() == digest]


def registro(numero: int, **campos) -> dict:
    base = {
        "idCompraItem": f"1234560500001202{6}{numero:05d}", "dataCompra": f"2026-{1 + numero % 9:02d}-15",
        "precoUnitario": 10.0 + (numero % 7), "quantidade": 100.0, "siglaUnidadeFornecimento": "EMB",
        "capacidadeUnidadeFornecimento": 200.0, "siglaUnidadeMedida": "G", "estado": "PA", "municipio": "BELÉM",
        "nomeUasg": "UNIDADE DE EXEMPLO", "esfera": "F", "marca": "MARCA EXEMPLO",
        "descricaoDetalhadaItem": "Item de exemplo", "niFornecedor": "11222333000181",
        "nomeFornecedor": "DISTRIBUIDORA EXEMPLO LTDA", "percentualMaiorDesconto": 0.0, "criterioJulgamento": "1",
        "dataHoraAtualizacaoItem": "2026-10-01T00:00:00",
    }
    return {**base, **campos}


def registros_de_teste() -> list[dict]:
    linhas = [registro(numero) for numero in range(40)]
    linhas.append(registro(41, precoUnitario=9000.0))
    linhas.append(registro(42, niFornecedor="00011122233", nomeFornecedor="FULANA SECRETA DE EXEMPLO"))
    linhas.append(registro(43, nomeFornecedor="11.222.333 BELTRANO SECRETO DE EXEMPLO"))
    linhas.append(registro(44, nomeFornecedor="CICRANO SECRETO DE EXEMPLO ME"))
    linhas.append(registro(45, marca=ATAQUE, nomeUasg='ORGAO "><img src=x onerror=alert(1)>',
                           descricaoDetalhadaItem="=HYPERLINK(\"http://exemplo.com\")",
                           nomeFornecedor=f"EMPRESA {ATAQUE} LTDA"))
    linhas.append(registro(46, idCompraItem='"><script>x</script>'))
    linhas.append(registro(47, precoUnitario=0))
    return linhas


def test_pagina_escapa_todo_texto_da_fonte():
    linhas = prova.preparar(registros_de_teste())
    html = prova.pagina(999999, f"ITEM {ATAQUE}", linhas, "2026-11-13T00:00:00Z")
    assert "<script>alert" not in html and "<img src=x" not in html
    assert "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;" in html
    # Os únicos scripts e folhas de estilo são os arquivos locais.
    assert re.findall(r"<script[^>]*>", html) == ['<script src="prova.js">']
    assert "style=" not in html and "onerror=" not in html.replace("onerror=alert(1)&gt;", "")
    assert "default-src 'none'" in html and "http://" not in html.replace("http://exemplo.com", "")


def test_pessoa_fisica_e_empresario_individual_nao_aparecem():
    linhas = prova.preparar(registros_de_teste())
    html = prova.pagina(999999, "ITEM", linhas, "2026-11-13T00:00:00Z")
    conteudo_csv = prova.exportar_csv(linhas)
    for saida in (html, conteudo_csv):
        assert "SECRET" not in saida and "00011122233" not in saida and "11.222.333" not in saida
    assert "pessoa física (1)" in html and "empresário individual (1)" in html
    assert "sem confirmação de pessoa jurídica (1)" in html
    assert "DISTRIBUIDORA EXEMPLO LTDA" in html


def test_link_so_para_o_dominio_da_compra_e_com_identificador_numerico():
    linhas = prova.preparar(registros_de_teste())
    links = {linha["link"] for linha in linhas}
    assert None in links
    assert all(link.startswith("https://cnetmobile.estaleiro.serpro.gov.br/") for link in links if link)
    assert all(re.fullmatch(r"[0-9]{17}", link.split("compra=")[1]) for link in links if link)


def test_valor_atipico_e_marcado_e_preco_zero_fica_de_fora():
    linhas = prova.preparar(registros_de_teste())
    assert [linha["preco"] for linha in linhas if linha["atipico"]] == [9000.0]
    assert all(linha["preco"] > 0 for linha in linhas)
    html = prova.pagina(999999, "ITEM", linhas, "2026-11-13T00:00:00Z")
    assert 'class="selo">valor atípico' in html
    assert palavras_com_prefixo(html) == []


@pytest.mark.parametrize("campos, classe, nota", [
    ({"percentualMaiorDesconto": 12.5, "criterioJulgamento": "D"}, "maior desconto",
     "Compras julgadas por maior desconto: 1."),
    # Na fonte, o código "2" vem com percentual zero.
    ({"percentualMaiorDesconto": 0.0, "criterioJulgamento": "2"}, "maior desconto",
     "Compras julgadas por maior desconto: 1."),
    ({"criterioJulgamento": "0"}, "critério não confirmado",
     "Compras com critério de julgamento não confirmado: 1."),
    ({"criterioJulgamento": " "}, "critério não confirmado",
     "Compras com critério de julgamento não confirmado: 1."),
])
def test_criterio_que_nao_e_preco_unitario_aparece_na_lista_mas_fica_fora_das_estatisticas(campos, classe, nota):
    base = registros_de_teste()
    sem = prova.preparar(base)
    com = prova.preparar(base + [registro(60, precoUnitario=14554400.0, **campos)])
    linha = next(linha for linha in com if linha["criterio"] != "preço unitário")
    assert linha["criterio"] == classe and linha["atipico"] is None
    assert [linha["preco"] for linha in com if linha["atipico"]] == [9000.0]
    html_sem = prova.pagina(999999, "ITEM", sem, "2026-11-13T00:00:00Z")
    html_com = prova.pagina(999999, "ITEM", com, "2026-11-13T00:00:00Z")
    # Números, gráficos e tabela de unidades são os mesmos com e sem essa compra.
    for padrao in (r'<dl class="numeros">.*?</dl>', r"<svg .*?</svg>", r'<section aria-labelledby="h-unidades">.*?</section>'):
        assert re.findall(padrao, html_com, re.S) == re.findall(padrao, html_sem, re.S)
    assert nota in html_com and "Essas compras aparecem na lista" in html_com
    assert "Essas compras aparecem na lista" not in html_sem
    assert f'R$ 14.554.400,00 <span class="selo neutro">{classe}</span>' in html_com
    tabela = list(csv.reader(io.StringIO(prova.exportar_csv(com)), delimiter=";"))
    cabecalho = tabela[0]
    fora = [linha for linha in tabela[1:] if linha[cabecalho.index("criterio_de_julgamento")] == classe]
    assert len(fora) == 1 and fora[0][cabecalho.index("valor_atipico")] == "não avaliado"
    assert {linha[cabecalho.index("criterio_de_julgamento")] for linha in tabela[1:]} == {"preço unitário", classe}


def test_criterio_fora_da_lista_interrompe_a_pagina():
    with pytest.raises(CriterioDesconhecido, match="'X'.*não está na lista conhecida"):
        prova.preparar(registros_de_teste() + [registro(61, criterioJulgamento="X")])


def test_busca_por_prefixo_acha_a_palavra_e_suas_variacoes():
    # O mecanismo, com uma palavra neutra: as palavras de juízo só existem como hash.
    prefixo = {(5, hashlib.sha256(b"compr").hexdigest())}
    assert palavras_com_prefixo("Compras e COMPRADOR; compra-se. Comp.", prefixo) == ["compras", "comprador", "compra"]
    assert len(PREFIXOS_DE_JUIZO) == 5


def test_csv_neutraliza_formula_e_mantem_preco_numerico():
    linhas = prova.preparar(registros_de_teste())
    tabela = list(csv.reader(io.StringIO(prova.exportar_csv(linhas)), delimiter=";"))
    cabecalho = tabela[0]
    descricoes = [linha[cabecalho.index("descricao")] for linha in tabela[1:]]
    assert "'=HYPERLINK(\"http://exemplo.com\")" in descricoes
    assert all(not celula.startswith(("=", "+", "-", "@")) for linha in tabela[1:] for celula in linha)
    assert float(tabela[1][cabecalho.index("preco_unitario")]) > 0


def test_registro_repetido_do_mesmo_item_vira_uma_linha():
    repetidos = [registro(1, precoUnitario=5.0, dataHoraAtualizacaoItem="2026-01-01T00:00:00"),
                 registro(1, precoUnitario=6.0, dataHoraAtualizacaoItem="2026-02-01T00:00:00")]
    linhas = prova.preparar(repetidos)
    assert len(linhas) == 1 and linhas[0]["preco"] == 6.0


@pytest.mark.parametrize("formatar", [prova.reais, site.preco])
def test_rotulo_que_ganha_casas_nao_repete_o_de_outro_grupo(formatar):
    """Com quatro casas, 0,0229453 e 0,0229547 estão em grupos diferentes; com cinco, os dois viram 0,02295."""
    cortes = estatistica.limites_das_faixas(0.022888909, 0.023077479, 20)
    rotulos = prova.rotulos_distintos(cortes, formatar)
    assert len(cortes) == len(set(cortes)) == len(set(rotulos)) == 21
    valores = [float(rotulo.removeprefix("R$ ").replace(",", ".")) for rotulo in rotulos]
    assert valores == sorted(valores)
    # O valor repetido fica com o mesmo texto, e a ordem da entrada não muda o texto de ninguém.
    assert prova.rotulos_distintos(cortes[::-1] + cortes, formatar) == rotulos[::-1] + rotulos


@pytest.mark.parametrize("formatar", [prova.reais, site.preco])
def test_so_o_rotulo_que_ainda_repete_ganha_mais_casas(formatar):
    assert prova.rotulos_distintos([10.0, 10.0011, 10.0012, 10.0012, 10.004, 11.0], formatar) == [
        "R$ 10,000", "R$ 10,0011", "R$ 10,0012", "R$ 10,0012", "R$ 10,004", "R$ 11,00"]
    assert prova.rotulos_distintos([], formatar) == []
