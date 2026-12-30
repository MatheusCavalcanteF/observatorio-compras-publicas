"""Medição 4 com registros fictícios: a conferência das compras sorteadas no módulo de contratações. Sem rede e sem cache."""
import json

import pytest

from investigacao import m04_codigo_no_tempo as m04
from investigacao.coleta import Resposta

COMPRA = "07001405900422025"  # UASG com zero à esquerda
OUTRA = "15018205900312026"


class MedicaoFalsa:
    """Responde por compra com (status, itens); a compra que não está na lista responde 404."""

    def __init__(self, respostas: dict):
        self.respostas, self.pedidos = respostas, []

    def obter(self, base, parametros=None):
        self.pedidos.append((base, dict(parametros or {})))
        status, itens = self.respostas.get(parametros["codigo"], (404, None))
        corpo = b"" if itens is None else json.dumps({"resultado": itens}).encode("utf-8")
        return Resposta(url=base, status=status, corpo=corpo, coletado_em="2026-11-25T00:00:00Z", do_cache=True)


def preco(compra: str, item: int = 1, **campos) -> dict:
    """O campo idCompra vem como número, sem o zero à esquerda."""
    return {"idCompra": int(compra), "idCompraItem": f"{compra}{item:05d}", "dataCompra": "2026-07-01", **campos}


def test_compra_de_uasg_com_zero_a_esquerda_e_consultada_com_17_digitos():
    m = MedicaoFalsa({COMPRA: (200, [{"idCompraItem": f"{COMPRA}00001", "codItemCatalogo": None, "temResultado": True},
                                     {"idCompraItem": f"{COMPRA}00002", "codItemCatalogo": 462824, "temResultado": False}])})
    precos = [preco(COMPRA), preco(COMPRA, 2), preco(COMPRA, 3), preco(OUTRA)]
    assert m04.compras_recentes(precos, "2026-06-01") == [COMPRA, OUTRA]
    conferencia = m04.conferir_compras(m, precos, [COMPRA])
    assert m.pedidos == [(m04.ITENS_POR_ID, {"tipo": "idCompra", "codigo": COMPRA})]
    assert conferencia == {"itens_conferidos": 3, "achados_no_modulo_de_contratacoes": 2, "com_codigo_la": 1, "com_resultado_la": 1,
                           "compras_nao_encontradas": 0}


def test_compras_recentes_ficam_depois_do_limite_e_tem_item():
    precos = [preco(COMPRA, dataCompra="2026-06-01"), preco(OUTRA), preco(OUTRA, 2), preco(COMPRA, dataCompra=None),
              preco(COMPRA, idCompraItem=None)]
    assert m04.compras_recentes(precos, "2026-06-01") == [OUTRA]
    assert m04.conferir_compras(MedicaoFalsa({}), precos, [OUTRA])["itens_conferidos"] == 2


@pytest.mark.parametrize("resposta", [(200, []), (204, None), (404, None)])
def test_compra_que_a_fonte_nao_tem_conta_como_nao_encontrada(resposta):
    conferencia = m04.conferir_compras(MedicaoFalsa({COMPRA: resposta}), [preco(COMPRA)], [COMPRA])
    assert (conferencia["compras_nao_encontradas"], conferencia["itens_conferidos"], conferencia["achados_no_modulo_de_contratacoes"]) == (1, 1, 0)


@pytest.mark.parametrize("status", [0, 400, 429, 500, 503])
def test_falha_da_consulta_interrompe_e_nao_vira_compra_nao_encontrada(status):
    for itens in (None, []):
        with pytest.raises(RuntimeError, match=f"Resposta {status} "):
            m04.conferir_compras(MedicaoFalsa({COMPRA: (status, itens)}), [preco(COMPRA)], [COMPRA])
