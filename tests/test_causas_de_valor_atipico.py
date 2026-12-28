"""Medição 13 com registros fictícios: sorteio, registro original, links e texto. Sem rede e sem cache."""
import json

import pytest

from investigacao import conferencia_dos_precos as conferencia
from investigacao import m13_causas_de_valor_atipico as causas
from investigacao.coleta import Resposta
from tests.test_prova_de_conceito import palavras_com_prefixo

ITEM = "0700140590042202500001"  # UASG com zero à esquerda: o caso que o campo idCompra perde


class MedicaoFalsa:
    """Responde a cada endereço com o corpo dado e guarda o que foi pedido."""

    def __init__(self, respostas: dict[str, dict]):
        self.respostas = respostas
        self.pedidos = []

    def obter(self, base, parametros=None):
        self.pedidos.append((base, dict(parametros or {})))
        corpo = self.respostas.get(base)
        return Resposta(url=base, status=200, corpo=json.dumps(corpo or {"resultado": []}).encode("utf-8"),
                        coletado_em="2026-11-25T00:00:00Z", do_cache=True)


def registro(**campos) -> dict:
    base = {"idCompraItem": ITEM, "idCompra": 7001405900422025, "precoUnitario": 50.0, "quantidade": 2.0,
            "dataCompra": "2026-01-15", "estado": "MG", "esfera": "E", "nomeUasg": "UNIDADE DE EXEMPLO",
            "descricaoDetalhadaItem": "Item de exemplo", "objetoCompra": "Compra de exemplo", "marca": "MARCA",
            "niFornecedor": "11222333000181", "nomeFornecedor": "FULANA DE TAL"}
    return base | campos


def linha(preco: float, marcado: dict) -> dict:
    grupo = {"n": 20, "q1": 8.0, "mediana": 10.0, "q3": 12.0}
    return {"codigo": 1, "unidade": "UN", "registro": registro(precoUnitario=preco), "grupo": grupo,
            "limites": {}, "marcado": marcado}


def test_identificador_da_compra_mantem_o_zero_a_esquerda():
    assert causas.identificador_da_compra(registro()) == "07001405900422025"
    with pytest.raises(ValueError):
        causas.identificador_da_compra(registro(idCompraItem="123"))


def test_registro_original_cai_no_legado_e_nao_leva_nomes():
    legado = {"resultado": [
        {"id_compra_item": "0700140590042202500002", "valor_homologado_item": "1.00"},
        {"id_compra_item": ITEM, "descricao_detalhada_item": "Item legado", "unidade_fornecimento": "Unidade",
         "quantidade_item": "2", "valor_estimado_item": "55.00", "valor_homologado_item": "50.00",
         "situacao_item": "homologado", "no_adjudic": "SERVIDORA EXEMPLO", "no_hom": "SERVIDOR EXEMPLO",
         "fornecedor_vencedor": "FULANA DE TAL"}]}
    m = MedicaoFalsa({causas.ITENS_DE_PREGAO_LEGADO: legado})
    original = causas.registro_original(m, registro())
    assert m.pedidos[0][1]["codigo"] == "07001405900422025"
    assert m.pedidos[1] == (causas.ITENS_DE_PREGAO_LEGADO, {"id_compra": "07001405900422025"})
    assert original["modulo"] == causas.MODULO_LEGADO
    assert original["valor_unitario_resultado"] == 50.0 and original["valor_unitario_estimado"] == 55.0
    tabela = causas.linha_da_tabela(linha(50.0, {1.5: True, 3.0: False}) | {"registro": registro()}, original, ["1,5"])
    texto = json.dumps(tabela, ensure_ascii=False)
    for nome in ("FULANA", "SERVIDOR", "11222333000181"):
        assert nome not in texto
    assert tabela["resultado_igual_ao_preco"] is True and tabela["razao_para_a_mediana"] == 5.0


def test_registro_original_sem_item_devolve_none():
    assert causas.registro_original(MedicaoFalsa({}), registro()) is None


def test_resultado_nao_depende_da_ordem_nem_do_preco_em_conferencia():
    sem_resultado = {"idCompraItem": ITEM, "valorUnitarioResultado": None}
    com_resultado = {"idCompraItem": ITEM, "quantidadeResultado": 2, "valorUnitarioResultado": 70., "codItemCatalogo": 100}
    outro_codigo = {**com_resultado, "codItemCatalogo": 101, "valorUnitarioResultado": 50.}
    for itens in ([sem_resultado, outro_codigo, com_resultado], [com_resultado, outro_codigo, sem_resultado]):
        m = MedicaoFalsa({causas.ITEM_POR_ID: {"resultado": itens}})
        original = causas.registro_original(m, registro(codigoItemCatalogo=100))
        assert original["valor_unitario_resultado"] == 70.
        assert len(m.pedidos) == 1


def test_resultados_ambiguos_nao_confirmam_o_preco_nem_consultam_o_legado():
    base = {"idCompraItem": ITEM, "quantidadeResultado": 2, "valorUnitarioResultado": 50.}
    for itens in ([base, {**base, "valorUnitarioResultado": 55.}],
                  [{**base, "quantidadeResultado": 3}, {**base, "quantidadeResultado": 4}]):
        m = MedicaoFalsa({causas.ITEM_POR_ID: {"resultado": itens}})
        assert causas.registro_original(m, registro()) is None
        assert len(m.pedidos) == 1


def test_legado_com_mais_de_um_resultado_confere_a_quantidade():
    base = {"id_compra_item": ITEM, "quantidade_item": "3", "valor_homologado_item": "40"}
    m = MedicaoFalsa({causas.ITENS_DE_PREGAO_LEGADO: {"resultado": [base, {**base, "quantidade_item": "2", "valor_homologado_item": "60"}]}})
    assert causas.registro_original(m, registro())["valor_unitario_resultado"] == 60.


def test_amostra_repetivel_sem_duplicar_unidade_compradora_nem_reusar_causa():
    base = {"codigo": 100, "unidade": "CX 10 UN", "capacidade": 10., "criterio": conferencia.precos.PRECO_UNITARIO,
            "preco": 5., "motivo_da_unidade": conferencia.precos.PECA, "valor_atipico": True, "uf": "PA"}
    linhas = [dict(base, item=str(i), uasg=str(100000 + i // 2)) for i in range(20)]
    causas = {(str(i), 5.) for i in range(6)}
    amostra = conferencia.selecionar(linhas, causas)
    assert amostra == conferencia.selecionar(linhas, causas)
    assert len(amostra) == len({l["uasg"] for l in amostra}) == 4
    assert all((l["item"], l["preco"]) not in causas for l in amostra)


def test_conferencia_so_retorna_contagens():
    m = MedicaoFalsa({causas.ITEM_POR_ID: {"resultado": [{"idCompraItem": ITEM, "valorUnitarioResultado": 50.}]}})
    amostra = [{"registro": 1, "codigo": 100, "classe": 10, "uf": "PA", "unidade": "UN", "capacidade": 0.,
                "motivo_da_unidade": None, "valor_atipico": False, "preco": 50.}]
    resultado = conferencia.conferir(m, {1: registro()}, amostra)
    assert resultado["por_motivo"]["controle"] == {"igual": 1}
    assert not any(palavra in json.dumps(resultado) for palavra in (ITEM, "FULANA", "11222333000181"))


def test_link_do_pncp_so_com_numero_de_controle_valido():
    assert causas.link_do_pncp("00394452000103-1-019688/2026") == "https://pncp.gov.br/app/editais/00394452000103/2026/19688"
    for invalido in (None, "", "00394452000103-1-019688/2026/../x", "javascript:alert(1)", "1-1-1/2026",
                     "00394452000103-1-019688/2026\n", "00394452000104-1-019688/2026"):
        assert causas.link_do_pncp(invalido) is None


def test_link_do_pncp_aceita_orgao_com_cnpj_alfanumerico():
    link = "https://pncp.gov.br/app/editais/12ABC34501DE35/2026/7"
    assert causas.link_do_pncp("12ABC34501DE35-1-000007/2026") == link
    # Minúsculas passam pela normalização comum e o link sai com o CNPJ em maiúsculas.
    assert causas.link_do_pncp("12abc34501de35-1-000007/2026") == link
    for invalido in ("12ABC34501DE36-1-000007/2026", "00000000000000-1-000001/2026",
                     "12Aß34501DE35-1-000007/2026", "12AB.34501DE35-1-000007/2026"):
        assert causas.link_do_pncp(invalido) is None


# Documentos fictícios, os mesmos dos outros testes. CPF formatado não entra em linha versionada.
@pytest.mark.parametrize("texto", ["cpf 00011122233 no texto", "CNPJ 11.222.333/0001-81", "cnpj 11222333000181"])
def test_trecho_omite_numero_de_documento(texto):
    assert "[número omitido]" in causas.trecho(texto)
    assert not any(sequencia in causas.trecho(texto) for sequencia in ("11122233", "0001-81", "333000181"))


def test_trecho_encurta_texto_longo():
    assert len(causas.trecho("a " * 500)) == causas.TAMANHO_DO_TRECHO


@pytest.mark.parametrize("razao, esperado", [(1000.0, 3), (0.01, -2), (9.0, 1), (5.0, None), (1.05, None), (0, None)])
def test_potencia_de_dez(razao, esperado):
    assert causas.potencia_de_dez(razao) == esperado


def test_intervalo_de_wilson():
    inferior, superior = causas.intervalo_de_wilson(3, 30)
    assert 0.03 < inferior < 0.04 and 0.25 < superior < 0.27
    assert causas.intervalo_de_wilson(0, 30)[0] == 0.0 and causas.intervalo_de_wilson(30, 30)[1] == 1.0
    assert causas.intervalo_de_wilson(0, 0) is None


def test_sorteio_repete_e_so_pega_marcados():
    linhas = [linha(float(preco), {1.5: preco % 2 == 0, 3.0: preco % 4 == 0}) for preco in range(1, 200)]
    for multiplo in causas.MULTIPLOS:
        primeiro, segundo = causas.sortear(linhas, multiplo), causas.sortear(linhas, multiplo)
        assert primeiro == segundo and len(primeiro) == causas.SORTEADOS_POR_MULTIPLO
        assert all(escolhida["marcado"][multiplo] for escolhida in primeiro)
    poucas = [linha(1.0, {1.5: True, 3.0: True}) for _ in range(3)]
    assert len(causas.sortear(poucas, 3.0)) == 3


def test_conferencia_aponta_falta_sobra_e_causa_fora_da_lista(monkeypatch):
    monkeypatch.setattr(causas, "CAUSAS", {"1": (causas.UNIDADE, "x"), "2": ("outra", "y"), "3": (causas.NAO_DEU, "z")})
    problemas = causas.conferir_causas(["1", "2", "4"])
    assert "sem causa: 4" in problemas
    assert "causa sem linha sorteada: 3" in problemas
    assert "causa fora da lista em 2: outra" in problemas


def test_causas_gravadas_tem_chave_valida_e_evidencia_sem_palavra_de_juizo():
    for chave, (causa, evidencia) in causas.CAUSAS.items():
        assert chave.isdigit() and len(chave) == 22
        assert causa in causas.CAUSAS_POSSIVEIS and evidencia.strip()
        assert palavras_com_prefixo(evidencia) == []
