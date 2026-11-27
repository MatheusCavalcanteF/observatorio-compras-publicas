"""Testes da contagem de fornecedores da medição 7. Sem rede; documentos fictícios."""
from investigacao import m07_amostra_resultados as m07


def test_fornecedores_distintos_contam_so_cnpj_valido():
    linhas = [
        {"niFornecedor": "11222333000181"},
        {"niFornecedor": "11.222.333/0001-81"},   # o mesmo, formatado
        {"niFornecedor": "44555666000199"},
        {"niFornecedor": ""}, {"niFornecedor": None}, {},   # sem identificador
        {"niFornecedor": "11.222.***/0001-**"},            # mascarado
        {"niFornecedor": "00011122233"},                   # 11 dígitos
        {"niFornecedor": "１１２２２３３３０００１８１"},     # dígitos de largura cheia
    ]
    assert m07.contar_fornecedores(linhas) == {"distintos": 2, "linhas_sem_cnpj_valido": 6}


def test_linhas_sem_identificador_nao_viram_um_fornecedor():
    assert m07.contar_fornecedores([{"niFornecedor": ""}] * 3) == {"distintos": 0, "linhas_sem_cnpj_valido": 3}
    assert m07.contar_fornecedores([]) == {"distintos": 0, "linhas_sem_cnpj_valido": 0}
