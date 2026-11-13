"""A página da prova de conceito com registros fictícios e texto hostil. Sem rede e sem cache."""
import csv
import io
import re

from investigacao import m09_prova_de_conceito as prova

ATAQUE = '<script>alert("x")</script>'


def registro(numero: int, **campos) -> dict:
    base = {
        "idCompraItem": f"1234560500001202{6}{numero:05d}", "dataCompra": f"2026-{1 + numero % 9:02d}-15",
        "precoUnitario": 10.0 + (numero % 7), "quantidade": 100.0, "siglaUnidadeFornecimento": "EMB",
        "capacidadeUnidadeFornecimento": 200.0, "siglaUnidadeMedida": "G", "estado": "PA", "municipio": "BELÉM",
        "nomeUasg": "UNIDADE DE EXEMPLO", "esfera": "F", "marca": "MARCA EXEMPLO",
        "descricaoDetalhadaItem": "Item de exemplo", "niFornecedor": "11222333000181",
        "nomeFornecedor": "DISTRIBUIDORA EXEMPLO LTDA", "percentualMaiorDesconto": 0.0,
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
    for termo in ("superfatur", "irregular", "suspeit", "fraude"):
        assert termo not in html.lower()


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
