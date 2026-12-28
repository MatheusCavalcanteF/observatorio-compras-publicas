"""Revisão das embalagens com registros artificiais e sem acesso à rede."""
import json

import pytest

from investigacao import m17_verificacao_de_unidade as m17
from investigacao import m22_servicos_e_referencias as m22
from investigacao import revisao_embalagens as revisao
from observatorio import precos
from tests.ficticio import registro


def carga():
    itens = [registro(i, idCompraItem=f"{i:017d}00001", precoUnitario=10.0) for i in range(1, 23)]
    itens[-2].update(capacidadeUnidadeFornecimento=None)
    itens[-1].update(codigoItemCatalogo=101)
    return precos.juntar([itens])["registros"]


def test_revisao_distingue_embalagem_de_grupo_pequeno_e_preserva_as_causas():
    registros = carga()
    causas = {(r["idCompraItem"], 10.): m17.UNIDADE for r in registros.values()}
    resultado = revisao.medir(registros, causas)
    leitura = resultado["unidade"]["leitura_da_medicao_13"]
    assert leitura["total_original"] == 22 and leitura["precos_lidos"] == 20
    assert leitura["fora_da_avaliacao"] == {precos.SEM_CAPACIDADE: 1, "grupo abaixo do mínimo": 1}
    assert resultado["materiais"]["precos"] == 21
    assert resultado["materiais"]["grupos_com_10_compras_tambem"] == 1
    assert resultado["maior_fornecedor_sobre_todos"]["por_numero_de_registros"]["mediana"] == 1
    texto = json.dumps(resultado, ensure_ascii=False)
    for campo in ("idCompraItem", "niFornecedor", "nomeFornecedor"):
        assert registros[1][campo] not in texto


def test_uma_repeticao_nao_compensa_causa_ausente():
    linhas = precos.tratar(carga())
    causas = {(l["item"], l["preco"]): m17.UNIDADE for l in linhas}
    with pytest.raises(RuntimeError, match="ausente ou repetido"):
        m17.medir([linhas[0], *linhas[:-1]], causas)


def test_carga_sem_grupo_suficiente_nao_da_limite():
    linhas = precos.tratar(carga())[:10]
    assert m22.resumir_materiais(linhas)["entre_precos"] is None
    with pytest.raises(m22.MedicaoParada, match="Nenhum grupo"):
        m22.medir_materiais(linhas)
