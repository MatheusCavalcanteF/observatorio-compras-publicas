from investigacao import amostra


def test_meses_entre_atravessa_o_ano():
    assert amostra.meses_entre("2025-11", "2026-02") == ["2025-11", "2025-12", "2026-01", "2026-02"]


def test_sorteio_de_dias_e_reprodutivel_e_valido():
    meses = amostra.meses_entre("2026-01", "2026-03")
    dias = amostra.sortear_dias(meses, 2, semente=7)
    assert dias == amostra.sortear_dias(meses, 2, semente=7)
    assert dias != amostra.sortear_dias(meses, 2, semente=8)
    assert len(dias) == 6 and len(set(dias)) == 6
    assert all(dia[:7] in meses for dia in dias)
    assert all(int(dia[8:]) <= 28 for dia in dias if dia.startswith("2026-02"))


def test_dia_seguinte_vira_o_mes():
    assert amostra.dia_seguinte("2026-02-28") == "2026-03-01"


def test_reparticao_proporcional_soma_o_pedido():
    partes = amostra.repartir_proporcional({"a": 100, "b": 300, "c": 600}, 10)
    assert partes == {"a": 1, "b": 3, "c": 6}


def test_reparticao_usa_maiores_restos():
    partes = amostra.repartir_proporcional({"a": 10, "b": 10, "c": 11}, 4)
    assert sum(partes.values()) == 4 and partes["c"] == 2


def test_reparticao_nao_passa_do_total_da_chave():
    partes = amostra.repartir_proporcional({"a": 2, "b": 1000}, 600)
    assert partes["a"] <= 2 and sum(partes.values()) == 600
    assert amostra.repartir_proporcional({"a": 2, "b": 3}, 50) == {"a": 2, "b": 3}


def test_dia_sem_paginas_fica_de_fora():
    assert amostra.repartir_proporcional({"a": 0, "b": 5}, 3) == {"b": 3}


def test_paginas_sorteadas_sem_repeticao_e_reprodutiveis():
    totais = {"2026-01-05": 40, "2026-01-20": 120}
    pares = amostra.sortear_paginas(totais, 16, semente=1)
    assert pares == amostra.sortear_paginas(totais, 16, semente=1)
    assert len(pares) == len(set(pares)) == 16
    assert sum(1 for dia, _ in pares if dia == "2026-01-20") == 12
    assert all(1 <= pagina <= totais[dia] for dia, pagina in pares)


def test_intervalo_por_conglomerado_contem_a_proporcao():
    grupos = [(10, 100), (30, 100), (20, 100), (25, 100), (15, 100)]
    baixo, alto = amostra.intervalo_por_conglomerado(grupos, semente=1, repeticoes=500)
    assert baixo < 0.20 < alto and 0.05 < baixo and alto < 0.35
