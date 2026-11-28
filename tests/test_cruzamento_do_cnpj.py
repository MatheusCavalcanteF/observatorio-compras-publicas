"""Testes da medição 15 que não usam rede nem os arquivos da Receita. CNPJs e naturezas fictícios."""
import itertools
import json

import pytest

from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import privacidade as p
from investigacao.documento import digitos_verificadores_cnpj


def cnpj(base12: str) -> str:
    return base12 + digitos_verificadores_cnpj(base12)


NATUREZAS = [None, "2135", "2062", "2240", "2305", "4120", "0000", "8885", "9999", "2054", "1031"]
QUADROS = [None, (0, "nenhum"), (1, "1"), (1, "2"), (1, "3"), (1, "misto"), (2, "2"), (3, "misto"),
           (1, "indeterminado"), (0, "indeterminado"), (2, "indeterminado")]


@pytest.mark.parametrize("natureza,mei,socios", list(itertools.product(NATUREZAS, [False, True], QUADROS)))
def test_motivo_concorda_com_a_regra_de_mascaramento(natureza, mei, socios):
    cadastro = p.Cadastro(natureza=natureza, mei=mei, socios=socios)
    classe, porque = m15.motivo(cadastro)
    assert classe == p.classificar_fornecedor(cnpj("112223330001"), cadastro=cadastro)
    assert porque


def _fornecedor(natureza, linhas, nome_de_pessoa=False):
    return {"naturezas": {natureza}, "linhas": linhas, "tipos": {"PJ"},
            "nome_no_padrao_de_empresario_individual": nome_de_pessoa}


def _amostra():
    return {"linhas": 10, "fornecedores": {
        cnpj("112223330001"): _fornecedor("2062", 3),         # limitada, um sócio PF
        cnpj("112223330002"): _fornecedor("2062", 1),         # mesma raiz, outra filial
        cnpj("445556660001"): _fornecedor("2135", 2, True),   # MEI
        cnpj("778889990001"): _fornecedor("2054", 1),         # S.A., natureza mudou
        cnpj("12ABC3450001"): _fornecedor(None, 1),           # fora da base
        cnpj("556667770001"): _fornecedor("2135", 2, True),   # era empresário individual, hoje limitada de dois sócios
    }}


def test_classificacao_da_amostra_conta_classes_motivos_e_naturezas():
    natureza = {"11222333": "2062", "44555666": "2135", "77888999": "2046", "55666777": "2062"}
    opcao_mei = {"44555666": "S", "11222333": "N"}
    socios = {"11222333": [1, "2"], "55666777": [2, "misto"]}
    r = m15.classificar_amostra(_amostra(), natureza, opcao_mei, socios)
    assert (r["fornecedores_distintos"], r["visiveis"], r["mascarados"]) == (6, 2, 4)
    assert r["por_classe"] == {p.UMA_PESSOA: 2, p.PESSOA_JURIDICA: 2, p.MEI: 1, p.SEM_CONFIRMACAO: 1}
    assert (r["fora_da_base"], r["natureza_fora_da_tabela"]) == (1, 0)
    assert r["linhas_da_amostra_por_classe"][p.UMA_PESSOA] == 4
    assert r["por_natureza"]["2062"] == {p.UMA_PESSOA: 2, p.PESSOA_JURIDICA: 1}
    assert r["natureza_da_fonte_contra_a_do_cadastro"] == {"igual": 3, "diferente": 2, "fora da base": 1}
    assert r["naturezas_que_mudaram"] == {"2054 -> 2046": 1, "2135 -> 2062": 1}
    assert r["opcao_pelo_mei"] == {"N": 2, "fora do Simples": 3, "S": 1}
    assert r["limitadas_por_quadro_de_socios"] == {"1 sócio(s), tipo 2": 2, "2 sócio(s), tipo misto": 1}
    # Era empresário individual na data da compra; no cadastro de hoje é limitada de dois sócios e aparece.
    transicoes = r["classe_pela_natureza_da_fonte_contra_classe_pelo_cadastro"]
    assert transicoes[f"{p.MEI} -> {p.PESSOA_JURIDICA}"] == 1
    assert transicoes[f"{p.SEM_CONFIRMACAO} -> {p.UMA_PESSOA}"] == 2
    assert r["com_nome_no_padrao_de_empresario_individual_na_fonte"] == {
        f"{p.MEI} -> {p.MEI}": 1, f"{p.MEI} -> {p.PESSOA_JURIDICA}": 1}
    assert r["visiveis_com_nome_no_padrao_de_empresario_individual_na_fonte"] == 1


def test_classificacao_nao_traz_cnpj_nem_raiz():
    natureza = {"11222333": "2062", "44555666": "2135"}
    r = m15.classificar_amostra(_amostra(), natureza, {}, {})
    texto = json.dumps(r, ensure_ascii=False)
    for documento in _amostra()["fornecedores"]:
        assert documento not in texto and documento[:8] not in texto


@pytest.mark.parametrize("perfil,veredito", [
    ({"bytes_fora_do_ascii": 0, "valido_em_utf8": True, "bytes_de_controle_c1": 0}, "só ASCII"),
    ({"bytes_fora_do_ascii": 5, "valido_em_utf8": True, "bytes_de_controle_c1": 0}, "contraria"),
    ({"bytes_fora_do_ascii": 5, "valido_em_utf8": False, "bytes_de_controle_c1": 2}, "cp1252"),
    ({"bytes_fora_do_ascii": 5, "valido_em_utf8": False, "bytes_de_controle_c1": 0}, "compatível com latin-1"),
])
def test_veredito_da_codificacao(perfil, veredito):
    assert veredito in m15._codificacao(perfil)


@pytest.mark.parametrize("ocorrencias,mesmo,seguidas", [
    ([("Empresas2.zip", 10), ("Empresas2.zip", 11)], True, True),
    ([("Empresas2.zip", 11), ("Empresas2.zip", 10)], True, True),
    ([("Empresas2.zip", 10), ("Empresas2.zip", 12)], True, False),
    ([("Empresas2.zip", 10), ("Empresas3.zip", 11)], False, False),
])
def test_forma_da_repeticao_nao_leva_arquivo_nem_linha(ocorrencias, mesmo, seguidas):
    detalhe = {"ocorrencias": [{"arquivo": a, "linha": n} for a, n in ocorrencias],
               "colunas_diferentes": ["porte"], "na_amostra_da_medicao_7": False}
    forma = m15.forma_da_repeticao(detalhe)
    assert forma == {"ocorrencias": 2, "mesmo_arquivo": mesmo, "linhas_seguidas": seguidas,
                     "colunas_diferentes": ["porte"], "na_amostra_da_medicao_7": False}
    assert "Empresas" not in json.dumps(forma)


def test_valor_diferente_do_mesmo_cnpj_em_dois_arquivos_para():
    total = {"11222333": "2062"}
    m15._juntar_valores(total, {"11222333": "2062", "44555666": "2135"}, "Empresas")
    assert total == {"11222333": "2062", "44555666": "2135"}
    with pytest.raises(m15.MedicaoInterrompida, match="dois arquivos de Empresas"):
        m15._juntar_valores(total, {"11222333": "2240"}, "Empresas")


def test_passo_desconhecido_nao_roda_nada(capsys):
    assert m15.main(["tudo"]) == 2 and m15.main([]) == 2
    assert "baixar|conferir|repetidos|socios|resultado" in capsys.readouterr().err


def test_mes_e_pasta_sao_fixos_e_ficam_fora_do_git():
    assert m15.MES == "2026-11"
    assert m15.PASTA_DO_MES.parts[-3:] == ("dados", "cnpj", "2026-11")


def test_memoria_do_processo_e_medida():
    medida = m15.memoria()
    assert medida["pico_mib"] and medida["pico_mib"] > 1
