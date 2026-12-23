"""Testes da chave de deduplicação da medição 11. Sem rede e sem cache."""
import pytest

from investigacao import m11_volume_e_tamanho as m11


def test_juntar_registros_mantem_dois_registros_do_mesmo_item_de_compra():
    r1 = {"idItemCompra": 101, "idCompraItem": "1234560500001202600001", "precoUnitario": 10.0}
    r2 = {"idItemCompra": 102, "idCompraItem": "1234560500001202600001", "precoUnitario": 12.0}
    registros = m11.juntar_registros([[r1, r2], [dict(r1)]])
    assert set(registros) == {101, 102}


@pytest.mark.parametrize("chave", [None, "101", 101.0, True])
def test_juntar_registros_recusa_sem_id_item_compra_inteiro(chave):
    with pytest.raises(ValueError, match="idItemCompra"):
        m11.juntar_registros([[{"idItemCompra": chave, "idCompraItem": "x"}]])
