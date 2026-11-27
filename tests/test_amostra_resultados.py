"""Testes da contagem de fornecedores e de natureza da medição 7. Sem rede; documentos fictícios,
salvo o exemplo de CNPJ alfanumérico publicado pela Receita."""
import pytest

from investigacao import m07_amostra_resultados as m07


def test_fornecedores_distintos_contam_so_cnpj_valido():
    linhas = [
        {"niFornecedor": "11222333000181"},
        {"niFornecedor": "11.222.333/0001-81"},   # o mesmo, formatado
        {"niFornecedor": "44555666000181"},
        {"niFornecedor": "12.ABC.345/01DE-35"},   # alfanumérico
        {"niFornecedor": "12.abc.345/01de-35"},   # o mesmo, em minúsculas
        {"niFornecedor": ""}, {"niFornecedor": None}, {},   # sem identificador
        {"niFornecedor": "11.222.***/0001-**"},            # mascarado
        {"niFornecedor": "00011122233"},                   # 11 dígitos
        {"niFornecedor": "１１２２２３３３０００１８１"},     # dígitos de largura cheia
        {"niFornecedor": "abc11222333000181"},             # letras a mais
        {"niFornecedor": "44555666000199"},                # dígito verificador errado
    ]
    assert m07.contar_fornecedores(linhas) == {"distintos": 3, "linhas_sem_cnpj_valido": 8}


def test_linhas_sem_identificador_nao_viram_um_fornecedor():
    assert m07.contar_fornecedores([{"niFornecedor": ""}] * 3) == {"distintos": 0, "linhas_sem_cnpj_valido": 3}
    assert m07.contar_fornecedores([]) == {"distintos": 0, "linhas_sem_cnpj_valido": 0}


@pytest.mark.parametrize("valor,formato", [
    ("", "vazio"), (None, "vazio"), ("   ", "vazio"),
    ("***.111.222-**", "mascarado na fonte"),
    ("00011122233", "11 dígitos (formato de CPF)"),
    ("11.222.333/0001-81", "CNPJ válido, só dígitos"),
    ("12.ABC.345/01DE-35", "CNPJ válido, com letras"),
    ("12.ABC.345/01DE-36", "formato de CNPJ, dígito verificador errado"),
    ("abc11222333000181", "outro"),
    ("---", "outro"), ("./-", "outro"),          # só separadores não é vazio
    ("00.000.000/0000-00", "formato de CNPJ, dígito verificador errado"),
])
def test_formato_do_documento(valor, formato):
    assert m07.formato_do_documento(valor) == formato


@pytest.mark.parametrize("natureza,ausente", [
    (None, True), ("", True), ("   ", True),
    (0, False), ("0000", False), ("2062", False), (2062, False),
])
def test_sem_natureza_juridica_usa_a_regra_de_ausencia_do_mascaramento(natureza, ausente):
    assert m07.sem_natureza_juridica({"naturezaJuridicaId": natureza}) is ausente


@pytest.mark.parametrize("natureza", ["2135", 2135, "213-5", " 2135 "])
def test_empresario_individual_reconhecido_em_qualquer_forma(natureza):
    assert m07.e_individual({"naturezaJuridicaId": natureza})
