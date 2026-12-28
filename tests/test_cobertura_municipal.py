"""A medição usa só respostas inventadas, sem rede nem arquivos de compras."""
import json

import pytest

from investigacao import cobertura_municipal as cobertura, m08_pncp as m08
from tests.ficticio import INDUSTRIA, cnpj

DIA = "2026-01-05"
OUTRO = "2026-01-06"
CAMPO = "numeroControlePNCP"


def compra(n, codigo="1100015", dia=DIA, origem="Outro sistema", esfera="M"):
    return {CAMPO: f"{INDUSTRIA}-1-{n:06d}/2026", "orgaoEntidade": {"esferaId": esfera},
            "unidadeOrgao": {"codigoIbge": codigo}, "usuarioNome": origem, "dia": dia}


def medir(linhas, base=(), itens=()):
    contagens = {d: sum(c["dia"] == d for c in base) for d in (DIA, OUTRO)}
    totais = {d: {"por_modalidade_do_compras_gov": {1: n}, "linhas_recebidas_por_modalidade": {1: n},
                  "contratacoes": n} for d, n in contagens.items()}
    return cobertura.medir(linhas, itens, {c[CAMPO]: c for c in base}, totais, m08.ORIGEM_COMPRAS, range(1, 2))


def test_intersecao_por_dia_e_no_periodo_com_precedencia_da_chave():
    a, b, c = compra(1), compra(2, dia=OUTRO), compra(3, 1100023)
    d = compra(4, "1100023", dia=OUTRO)
    r = medir([a, a, b, c, d, compra(5, esfera="E"), compra(6, esfera="F")], [a])
    assert r["comparacao_completa"]
    assert r["periodo"] == {
        "contratacoes": 4, "sem_codigo_municipal_valido": 0, "encontradas_no_compras_gov": 1,
        "inconclusivas": 0, "outros_sistemas_sem_correspondencia": 3, "codigos_comuns": 1,
        "codigos_so_nos_outros_sistemas": 1}
    assert r["dias"][DIA]["codigos_so_nos_outros_sistemas"] == 1
    assert r["dias"][OUTRO]["codigos_so_nos_outros_sistemas"] == 2
    assert medir([a], [a])["periodo"]["codigos_so_nos_outros_sistemas"] == 0


def test_origens_divergentes_nao_apagam_correspondencia_comprovada():
    a, b = compra(1), compra(2)
    r = medir([a, b, compra(1, origem=m08.ORIGEM_COMPRAS)], [a])
    assert r == medir([a, b], [a])
    assert r["periodo"]["codigos_comuns"] == 1


@pytest.mark.parametrize("linhas", [
    [{**compra(1, origem=m08.ORIGEM_COMPRAS), CAMPO: None}],
    [compra(1), compra(1, "1100023")],
    [compra(1), compra(1, esfera="E")],
])
def test_descartes_impedem_exclusividade_so_onde_ha_incerteza(linhas):
    r = medir([*linhas, compra(2), compra(3, dia=OUTRO)])
    assert r["periodo"]["codigos_so_nos_outros_sistemas"] == 0
    assert r["dias"][DIA]["codigos_so_nos_outros_sistemas"] == 0
    assert r["dias"][OUTRO]["codigos_so_nos_outros_sistemas"] == 1


def test_conflitos_e_lacunas_nao_criam_municipios():
    a = compra(1)
    linhas = [a, compra(1, esfera="F"), compra(2, None), compra(3, "0000000"), compra(4, "11A0000"),
              compra(5, origem=" "), compra(6, origem=" Compras.GOV.br "), compra(7),
              {**a, CAMPO: ""}, {**a, CAMPO: None}, {**a, CAMPO: "invalido"}]
    r = medir(linhas)
    assert r["chaves_com_conflito"] == 1
    assert r["linhas_municipais_sem_chave_valida"] == 3
    assert r["periodo"]["contratacoes"] == 6
    assert r["periodo"]["sem_codigo_municipal_valido"] == 3
    assert r["periodo"]["inconclusivas"] == 2
    assert r["periodo"]["codigos_so_nos_outros_sistemas"] == 0
    assert r == medir(linhas[::-1])


@pytest.mark.parametrize("contagens", [{1: "status 500"}, {}, {1: 2}, {1: True}])
def test_referencia_incompleta_nao_sustenta_exclusividade(contagens):
    a, b = compra(1), compra(2, "1100023")
    totais = {DIA: {"por_modalidade_do_compras_gov": contagens}}
    r = cobertura.medir([a, b], [], {a[CAMPO]: a}, totais, m08.ORIGEM_COMPRAS, range(1, 2))
    assert not r["comparacao_completa"]
    assert r["periodo"]["encontradas_no_compras_gov"] == 1
    assert r["periodo"]["inconclusivas"] == 1
    assert r["periodo"]["outros_sistemas_sem_correspondencia"] is None
    assert r["dias"][DIA]["codigos_so_nos_outros_sistemas"] is None


def test_total_global_nao_esconde_diferencas_por_dia_ou_modalidade():
    a, b = compra(1), compra(2, dia=OUTRO)
    def dia(n, m):
        return {"contratacoes": 1, "por_modalidade_do_compras_gov": {1: n, 2: m},
                "linhas_recebidas_por_modalidade": {1: 1, 2: 0}}
    base = {a[CAMPO]: a, b[CAMPO]: b}
    for totais in ({DIA: dia(2, 0), OUTRO: dia(0, 0)}, {DIA: dia(0, 1), OUTRO: dia(1, 0)}):
        r = cobertura.medir([a, b], [], base, totais, m08.ORIGEM_COMPRAS, range(1, 3))
        assert not r["comparacao_completa"]


def test_nao_expande_caracteres_para_formar_uma_chave():
    chave = cnpj("SS3334440001") + "-1-000001/2026"
    assert cobertura.controle(chave.lower()) == chave
    assert cobertura.controle(chave.replace("SS", "ß")) is None


def test_intersecao_dos_campos_por_item_sem_identificadores_ou_texto_livre():
    a, b = compra(1), compra(2)
    item = {"numeroItem": 1, "materialOuServico": "M", "temResultado": True, "unidadeMedida": "caixa 10",
            "catalogoCodigoItem": "123", "descricao": "texto que nunca sai", "fornecedor": INDUSTRIA}
    pares = [(a, [item, {**item, "numeroItem": "0 1"}, {**item, "numeroItem": "01"}, {**item, "numeroItem": 2},
                  {**item, "numeroItem": 2, "unidadeMedida": "caixa 50"}, {**item, "numeroItem": None},
                  {**item, "numeroItem": 3, "materialOuServico": "S"}, {**item, "numeroItem": 4, "unidadeMedida": " "},
                  {**item, "numeroItem": 5, "temResultado": "false"}, {**item, "numeroItem": 6, "catalogoCodigoItem": 0}]),
             (b, [item])]
    r = medir([a, b], itens=pares)
    assert r["itens_por_grupo"]["outros_sistemas_sem_correspondencia"] == {
        "linhas_sem_numero": 2, "itens_conflitantes": 1, "itens_distintos_sem_conflito": 6, "materiais": 5,
        "materiais_com_unidade_preenchida": 4, "materiais_com_codigo_unidade_e_resultado": 2}
    for texto in (INDUSTRIA, "texto que nunca sai", "Outro sistema", "1100015", "caixa"):
        assert texto not in json.dumps(r)


def test_medicao_gera_novo_bloco_sem_consultas_extras(monkeypatch):
    a, b = compra(1), compra(2, "1100023")
    saida = {}
    monkeypatch.setattr(m08, "Medicao", object)
    monkeypatch.setattr(m08, "dias_da_medicao", lambda: [DIA])
    monkeypatch.setattr(m08, "amostra_de_contratacoes", lambda m, dias: ([a, b], [a, b], {DIA + "|1": 2}, {1: "fictícia"}))
    contagens = {i: int(i == 1) for i in m08.MODALIDADES}
    monkeypatch.setattr(m08, "contratacoes_compras_gov", lambda m, dia: ({a[CAMPO]: a}, contagens, contagens))
    monkeypatch.setattr(m08, "itens_das_sorteadas", lambda m, unicos: [(a, []), (b, [])])
    monkeypatch.setattr(m08, "gravar", lambda nome, doc, m, resultado: saida.update(resultado))
    m08.main()
    assert saida["cobertura_municipal_na_amostra"]["periodo"]["codigos_so_nos_outros_sistemas"] == 1
    assert saida["amostra_pncp"]["contratacoes_distintas"] == 2
    assert saida["itens_no_pncp"]["sem_itens_na_resposta"] == 2


def test_paginas_conferem_linhas_e_mudanca_de_total_sem_rede(monkeypatch):
    class Fonte:
        status = 200

        def obter(self, url, parametros):
            self.pagina = parametros["pagina"]
            return self

        def json(self):
            return {"totalRegistros": self.pagina, "totalPaginas": 2, "resultado": [compra(1)]}

    monkeypatch.setattr(m08, "MODALIDADES", range(1, 2))
    registros, declarados, recebidas = m08.contratacoes_compras_gov(Fonte(), DIA)
    assert len(registros) == 1
    assert declarados == {1: "total mudou entre páginas"}
    assert recebidas == {1: 2}
