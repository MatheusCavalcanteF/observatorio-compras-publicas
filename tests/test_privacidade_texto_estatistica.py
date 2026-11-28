"""Registros de teste são fictícios. Nomes de pessoas são inventados e documentos não são válidos."""
import csv
import io

import pytest

from investigacao import estatistica, privacidade, texto

EMPRESA = {"documento": "11222333000181", "nome": "DISTRIBUIDORA EXEMPLO LTDA", "tipo_pessoa": "PJ"}


@pytest.mark.parametrize("registro", [
    {"documento": "***.111.222-**", "nome": "FULANA DE EXEMPLO", "tipo_pessoa": "PF"},
    {"documento": "00011122233", "nome": "FULANA DE EXEMPLO"},
    {"documento": "", "nome": "FULANA DE EXEMPLO", "tipo_pessoa": "PF"},
    {"documento": "", "nome": "FULANA DE EXEMPLO"},
])
def test_pessoa_fisica_sai_sem_nome_e_sem_documento(registro):
    publico = privacidade.fornecedor_publico(**registro)
    assert publico == {"classe": privacidade.PESSOA_FISICA, "documento": None, "nome": None}


def test_documento_curto_sai_sem_nome_como_nao_reconhecido():
    publico = privacidade.fornecedor_publico("123", "FULANA DE EXEMPLO")
    assert publico == {"classe": privacidade.NAO_RECONHECIDO, "documento": None, "nome": None}


@pytest.mark.parametrize("registro", [
    {"documento": "11222333000181", "nome": "11.222.333 FULANA DE EXEMPLO"},
    {"documento": "11222333000181", "nome": "11222333 FULANA DE EXEMPLO"},
    {"documento": "11222333000181", "nome": "FULANA DE EXEMPLO 00011122233"},
    {"documento": "11222333000181", "nome": "FULANA DE EXEMPLO", "natureza_juridica": "2135"},
])
def test_mei_recebe_o_mesmo_cuidado(registro):
    publico = privacidade.fornecedor_publico(**registro)
    assert publico == {"classe": privacidade.MEI, "documento": None, "nome": None}


def test_empresa_e_exibida():
    assert privacidade.fornecedor_publico(**EMPRESA) == {
        "classe": privacidade.PESSOA_JURIDICA, "documento": "11222333000181", "nome": "DISTRIBUIDORA EXEMPLO LTDA"}


@pytest.mark.parametrize("nome", ["FULANA DE EXEMPLO", "FULANA DE EXEMPLO ME", "MERCADINHO DA FULANA EPP",
                                  "SAMUEL EXEMPLO"])
def test_sem_natureza_juridica_e_sem_marca_de_sociedade_fica_mascarado(nome):
    publico = privacidade.fornecedor_publico("11222333000181", nome)
    assert publico == {"classe": privacidade.SEM_CONFIRMACAO, "documento": None, "nome": None}


def test_natureza_juridica_informada_decide():
    publico = privacidade.fornecedor_publico("11222333000181", "MERCADO EXEMPLO", natureza_juridica="2054")
    assert publico["classe"] == privacidade.PESSOA_JURIDICA and publico["nome"] == "MERCADO EXEMPLO"
    # Limitada sem o quadro de sócios pode ser de um sócio só: fica mascarada (test_privacidade_cadastro).
    limitada = privacidade.fornecedor_publico("11222333000181", "MERCADO EXEMPLO", natureza_juridica="2062")
    assert limitada["classe"] == privacidade.SEM_CONFIRMACAO and limitada["nome"] is None
    individual = privacidade.fornecedor_publico("11222333000181", "COMERCIAL EXEMPLO LTDA", natureza_juridica="2135")
    assert individual == {"classe": privacidade.MEI, "documento": None, "nome": None}


@pytest.mark.parametrize("nome", ["EXEMPLO S.A.", "EXEMPLO S/A", "COOPERATIVA EXEMPLO", "ASSOCIAÇÃO EXEMPLO",
                                  "EXEMPLO COMERCIO LIMITADA", "FUNDAÇÃO EXEMPLO"])
def test_marca_de_sociedade_permite_exibir(nome):
    assert privacidade.fornecedor_publico("11222333000181", nome)["classe"] == privacidade.PESSOA_JURIDICA


def test_razao_social_com_numero_no_meio_nao_e_tratada_como_mei():
    publico = privacidade.fornecedor_publico("11222333000181", "POSTO 2000 COMBUSTIVEIS LTDA")
    assert publico["classe"] == privacidade.PESSOA_JURIDICA


def test_fornecedor_vazio_e_nao_identificado():
    assert privacidade.fornecedor_publico(None, None)["classe"] == privacidade.NAO_IDENTIFICADO


def test_agregacao_junta_pessoas_fisicas_e_mei_em_uma_linha_cada():
    registros = [
        privacidade.fornecedor_publico(**EMPRESA),
        privacidade.fornecedor_publico(**EMPRESA),
        privacidade.fornecedor_publico("00011122233", "FULANA DE EXEMPLO"),
        privacidade.fornecedor_publico("99988877766", "BELTRANO DE EXEMPLO"),
        privacidade.fornecedor_publico("11222333000181", "11.222.333 FULANA DE EXEMPLO"),
    ]
    linhas = privacidade.agregar_fornecedores(registros)
    assert [linha["nome"] for linha in linhas] == [
        "DISTRIBUIDORA EXEMPLO LTDA", "pessoa física (2)", "empresário individual (1)"]
    assert "EXEMPLO 0" not in str(linhas) and "FULANA" not in str(linhas) and "BELTRANO" not in str(linhas)


def test_escape_de_html_cobre_marcacao_e_aspas():
    perigoso = '<img src=x onerror="alert(1)"> & \'aspas\''
    seguro = texto.escapar_html(perigoso)
    assert "<" not in seguro and ">" not in seguro and '"' not in seguro and "'" not in seguro
    assert seguro.startswith("&lt;img")
    assert texto.escapar_html(None) == "" and texto.escapar_html("a\x00b") == "ab"


@pytest.mark.parametrize("celula", ["=1+1", "+55 11", "-2+3", "@SOMA(A1)", "\t=1", "\r=1", "  =HYPERLINK(1)"])
def test_celula_que_parece_formula_e_neutralizada(celula):
    assert texto.neutralizar_celula(celula) == "'" + celula


def test_celula_comum_fica_igual():
    assert texto.neutralizar_celula("PNEU 175/70") == "PNEU 175/70"
    assert texto.neutralizar_celula(None) == ""


def test_csv_neutraliza_texto_e_preserva_numero():
    conteudo = texto.gerar_csv(["item", "preco"], [["=cmd|' /C calc'!A0", -3.5], ["milho; lata", 2]])
    linhas = list(csv.reader(io.StringIO(conteudo), delimiter=";"))
    assert linhas[1] == ["'=cmd|' /C calc'!A0", "-3.5"]
    assert linhas[2] == ["milho; lata", "2"]


def test_url_segura_so_aceita_https_de_dominio_conhecido():
    dominios = ("pncp.gov.br",)
    assert texto.url_segura("https://pncp.gov.br/app/editais/1/2026/3", dominios)
    assert texto.url_segura("javascript:alert(1)", dominios) is None
    assert texto.url_segura("https://pncp.gov.br.exemplo.com/x", dominios) is None
    assert texto.url_segura('https://pncp.gov.br/"onmouseover="x', dominios) is None
    assert texto.url_segura("http://pncp.gov.br/x", dominios) is None


@pytest.mark.parametrize("final", ["\n", "\r\n", "\r", " "])
def test_url_segura_recusa_url_terminada_em_quebra_de_linha_ou_espaco(final):
    dominios = ("pncp.gov.br",)
    assert texto.url_segura("https://pncp.gov.br/app/editais/1/2026/3" + final, dominios) is None
    assert texto.url_segura("https://pncp.gov.br" + final, dominios) is None


@pytest.mark.parametrize("bruta", ["Unidade", "UNIDADE", "Unidade  ", " unidade.", "UNIDADE "])
def test_unidades_que_so_diferem_na_escrita_ficam_iguais(bruta):
    assert texto.normalizar_unidade(bruta) == "UNIDADE"


def test_normalizacao_nao_junta_sinonimos():
    assert texto.normalizar_unidade("UN") != texto.normalizar_unidade("Unidade")
    assert texto.normalizar_unidade("Embalagem 200,00 G") == "EMBALAGEM 200,00 G"
    assert texto.normalizar_unidade("Litro") == "LITRO" and texto.normalizar_unidade("Caixa 1 Pç") == "CAIXA 1 PC"


def test_quartis_por_interpolacao():
    assert estatistica.quantil([1, 2, 3, 4, 5], 0.5) == 3
    assert estatistica.quantil([1, 2, 3, 4], 0.25) == 1.75
    resumo = estatistica.resumo([4, 0, 1, None, 3, 2])
    assert resumo["n"] == 4 and resumo["mediana"] == 2.5 and resumo["razao_max_min"] == 4


def test_regra_de_valor_atipico_usa_a_escala_de_proporcao():
    precos = [10.0] * 10 + [11.0] * 5 + [12.0] * 5 + [9.0] * 5
    limites = estatistica.limites_de_valor_atipico(precos)
    assert limites[0] < 9 and limites[1] > 12
    assert estatistica.e_valor_atipico(100.0, limites)
    assert estatistica.e_valor_atipico(0.5, limites)
    assert not estatistica.e_valor_atipico(11.5, limites)


def test_grupo_pequeno_nao_recebe_marcacao():
    assert estatistica.limites_de_valor_atipico([1, 2, 300]) is None
    assert not estatistica.e_valor_atipico(300, None)
