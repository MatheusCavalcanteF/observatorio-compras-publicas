"""Mascaramento pelo cruzamento com a base do CNPJ (decisão de 27/11/2026). Registros fictícios."""
import json
from pathlib import Path

import pytest

from investigacao import privacidade as p
from investigacao.privacidade import Cadastro

CNPJ = "11222333000181"
NOME = "FULANA DE EXEMPLO"
MASCARADO = {"documento": None, "nome": None}
M14 = Path(__file__).resolve().parent.parent / "investigacao" / "resultados" / "m14_arquivos_do_cnpj.json"


def classe(cadastro):
    publico = p.fornecedor_publico(CNPJ, NOME, cadastro=cadastro)
    if publico["classe"] != p.PESSOA_JURIDICA:
        assert {k: publico[k] for k in MASCARADO} == MASCARADO
    return publico["classe"]


@pytest.mark.parametrize("codigo,esperada", [
    ("2135", p.MEI),         # Empresário (Individual)
    ("2305", p.UMA_PESSOA),  # Empresa Individual de Responsabilidade Limitada (de Natureza Empresária)
    ("2313", p.UMA_PESSOA),  # Empresa Individual de Responsabilidade Limitada (de Natureza Simples)
    ("2321", p.UMA_PESSOA),  # Sociedade Unipessoal de Advocacia
    ("4014", p.UMA_PESSOA),  # Empresa Individual Imobiliária
    ("4090", p.UMA_PESSOA),  # Candidato a Cargo Político Eletivo
    ("4120", p.UMA_PESSOA),  # Produtor Rural (Pessoa Física)
    ("0000", p.SEM_CONFIRMACAO),  # Natureza Jurídica não informada
    ("8885", p.SEM_CONFIRMACAO),  # Natureza Jurídica não informada
])
def test_natureza_de_uma_pessoa_ou_nao_informada_e_mascarada(codigo, esperada):
    assert classe(Cadastro(natureza=codigo)) == esperada
    # Mesmo com quadro de vários sócios, e também quando a natureza vem da fonte, sem cruzamento.
    assert classe(Cadastro(natureza=codigo, socios=(3, "misto"))) == esperada
    assert p.classificar_fornecedor(CNPJ, NOME, natureza_juridica=codigo) == esperada


@pytest.mark.parametrize("codigo", ["2135", "2062", "2054", "3999"])
def test_opcao_pelo_mei_e_mascarada_qualquer_que_seja_a_natureza(codigo):
    assert classe(Cadastro(natureza=codigo, mei=True, socios=(2, "1"))) == p.MEI


def test_cnpj_fora_da_base_e_mascarado():
    assert classe(p.FORA_DA_BASE) == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("codigo", ["2062", "2240"])
@pytest.mark.parametrize("socios,esperada", [
    (None, p.SEM_CONFIRMACAO),       # sem quadro de sócios
    ((1, "2"), p.UMA_PESSOA),        # um sócio só, pessoa física
    ((1, "3"), p.UMA_PESSOA),        # um sócio só, estrangeiro
    ((1, "1"), p.PESSOA_JURIDICA),   # um sócio só, pessoa jurídica
    ((2, "2"), p.PESSOA_JURIDICA),
    ((3, "misto"), p.PESSOA_JURIDICA),
])
def test_sociedade_limitada_depende_do_quadro_de_socios(codigo, socios, esperada):
    assert classe(Cadastro(natureza=codigo, socios=socios)) == esperada


@pytest.mark.parametrize("codigo", ["2062", "2240"])
@pytest.mark.parametrize("socios", [
    (0, ""), (0, "nenhum"),          # nenhum sócio
    (1, 2), (1, "x"), (2, 1),         # tipo fora de "1", "2", "3" e "misto", ou em número
    (2, "indeterminado"),             # qualificação fora da tabela
    (True, "1"), ("1", "1"), (-1, "1"), (1.0, "1"),  # quantidade que não é inteiro positivo
    (1,), (1, "1", 1), "12", 7,       # fora da forma (número, tipo)
])
def test_quadro_de_socios_inesperado_fica_mascarado(codigo, socios):
    assert classe(Cadastro(natureza=codigo, socios=socios)) == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("tipo", ["2", "3", "misto"])
def test_um_socio_so_mascara_qualquer_tipo_que_nao_seja_pessoa_juridica(tipo):
    assert classe(Cadastro(natureza="2062", socios=(1, tipo))) == p.UMA_PESSOA


def test_limitada_sem_cruzamento_fica_mascarada():
    assert p.classificar_fornecedor(CNPJ, "MERCADO EXEMPLO LTDA", natureza_juridica="2062") == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("codigo", ["2054", "2046", "2143", "1031", "3999", "2232"])
def test_outras_naturezas_conhecidas_sao_exibidas(codigo):
    publico = p.fornecedor_publico(CNPJ, "EXEMPLO S.A.", cadastro=Cadastro(natureza=codigo))
    assert publico == {"classe": p.PESSOA_JURIDICA, "documento": CNPJ, "nome": "EXEMPLO S.A."}


@pytest.mark.parametrize("codigo", ["9999", "21", "", "abcd"])
def test_natureza_fora_da_tabela_e_mascarada(codigo):
    assert classe(Cadastro(natureza=codigo)) == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("natureza,fora", [
    ("9999", True), ("21", True), ("abcd", True), ("２０６２", True), (9999, True),
    ("2062", False), ("206-2", False), (" 2054 ", False), (2135, False), ("0000", False),
    ("", False), ("  ", False), (None, False),  # vazia é natureza não informada, contada à parte
])
def test_contagem_de_natureza_fora_da_tabela(natureza, fora):
    assert p.natureza_fora_da_tabela(natureza) is fora
    if fora:
        # Tudo o que a contagem acusa é de fato mascarado.
        assert p.classificar_fornecedor(CNPJ, NOME, natureza_juridica=natureza) == p.SEM_CONFIRMACAO


@pytest.mark.parametrize("codigo,esperada", [("213-5", p.MEI), ("230-5", p.UMA_PESSOA), ("206-2", p.SEM_CONFIRMACAO)])
def test_natureza_com_digito_separado_e_reconhecida(codigo, esperada):
    assert p.classificar_fornecedor(CNPJ, NOME, natureza_juridica=codigo) == esperada


def test_documento_de_pessoa_fisica_vence_o_cadastro():
    publico = p.fornecedor_publico("00011122233", NOME, cadastro=Cadastro(natureza="2054"))
    assert publico == {"classe": p.PESSOA_FISICA, **MASCARADO}


def test_agregacao_tem_linha_para_cnpj_de_uma_pessoa():
    registros = [p.fornecedor_publico(CNPJ, NOME, cadastro=Cadastro(natureza="2305")),
                 p.fornecedor_publico(CNPJ, NOME, cadastro=Cadastro(natureza="2062", socios=(1, "2")))]
    linhas = p.agregar_fornecedores(registros)
    assert [linha["nome"] for linha in linhas] == ["CNPJ de uma pessoa (2)"]
    assert "FULANA" not in str(linhas) and CNPJ not in str(linhas)


def test_listas_de_codigos_batem_com_a_tabela_da_receita():
    """As constantes saem da tabela lida pela medição 14 em 26/11/2026."""
    tabela = {n["codigo"]: n["descricao"] for n in json.loads(M14.read_text(encoding="utf-8"))["naturezas_juridicas"]["tabela"]}
    assert set(tabela) == p.NATUREZAS_CONHECIDAS
    uma_pessoa = {n["codigo"] for n in json.loads(M14.read_text(encoding="utf-8"))["naturezas_juridicas"]["uma_pessoa_so"]}
    assert uma_pessoa == p.NATUREZAS_DE_UMA_PESSOA | {p.NATUREZA_EMPRESARIO_INDIVIDUAL}
    assert all("não informada" in tabela[codigo] for codigo in p.NATUREZAS_NAO_INFORMADAS)
    assert all("Limitada" in tabela[codigo] and "Individual" not in tabela[codigo] for codigo in p.LIMITADAS)
