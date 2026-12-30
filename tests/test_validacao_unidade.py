"""Testes sintéticos do protocolo de validação independente do alerta de unidade.

Sem rede e sem leitura de arquivos de dados: toda carga, cadastro, leitura e adjudicação
são sintéticos em memória ou gravados em diretório temporário.
"""
from __future__ import annotations

import copy
import json
import math
import socket

import pytest

from investigacao import amostra, comum, m13_causas_de_valor_atipico as m13
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import validacao_unidade as vu
from observatorio import fornecedores, precos, retiradas
from tests import ficticio


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão de rede")

    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def _registro_sintetico(
    chave: int,
    *,
    codigo: int = 1000,
    compra_seq: int | None = None,
    preco: float = 100.0,
    quantidade: float = 10.0,
    capacidade: float = 50.0,
    sigla: str = "CX",
    medida: str | None = "UN",
    orgao: int | None = 26000,
    uasg: str | None = "150001",
    uf: str = "MG",
    esfera: str = "F",
    marca: str | None = "MARCA NEUTRA",
    ni_fornecedor: str | None = ficticio.DISTRIBUIDORA,
    nome_fornecedor: str | None = ficticio.RAZOES_SOCIAIS["33444555"],
    criterio: str = "V",
    descricao: str = "CANETA ESFEROGRAFICA CAIXA 50 UN",
    data: str = "2026-12-20",
    **extras,
) -> dict:
    seq = chave if compra_seq is None else compra_seq
    # Prefixo 99... garante disjunção total dos 56 casos de m13.CAUSAS.
    compra = f"99{(seq // 100000) % 10000:04d}059{seq % 100000:05d}202"
    item = f"{compra}{chave % 100000:05d}"
    base = {
        "idItemCompra": chave,
        "idCompraItem": item,
        "idCompra": int(compra),
        "codigoItemCatalogo": codigo,
        "descricaoItem": descricao,
        "codigoPdm": 700 + (codigo % 50),
        "nomePdm": "MATERIAL DE ESCRITORIO",
        "codigoClasse": 7510,
        "nomeClasse": "ARTIGOS DE ESCRITORIO",
        "dataCompra": data,
        "precoUnitario": preco,
        "quantidade": quantidade,
        "siglaUnidadeFornecimento": sigla,
        "capacidadeUnidadeFornecimento": capacidade,
        "siglaUnidadeMedida": medida,
        "estado": uf,
        "codigoMunicipio": 3106200,
        "municipio": "BELO HORIZONTE",
        "codigoUasg": uasg,
        "nomeUasg": "UNIDADE SINTETICA",
        "codigoOrgao": orgao,
        "esfera": esfera,
        "poder": "E",
        "marca": marca,
        "criterioJulgamento": criterio,
        "percentualMaiorDesconto": 0.0,
        "niFornecedor": ni_fornecedor,
        "nomeFornecedor": nome_fornecedor,
        "tipoPessoa": None,
        "dataHoraAtualizacaoItem": "2026-12-21T00:00:00",
    }
    return {**base, **extras}


def _construir_base_quatro_estratos(
    *,
    n_controle: int = 80,
    n_peca: int = 4,
    n_lote: int = 4,
    n_atipico: int = 4,
    grupos: int = 2,
) -> tuple[dict[int, dict], list[dict]]:
    """Cria carga sintética com os 4 estratos bem separados em múltiplos grupos >= 20."""
    registros: dict[int, dict] = {}
    chave = 1
    for g in range(grupos):
        codigo = 2000 + g
        # Preços centrais em torno de 100 (AIQ estreita: 98..102) para separar os 4 estratos.
        for i in range(n_controle // grupos):
            preco = 98.0 + (i % 5)
            reg = _registro_sintetico(
                chave,
                codigo=codigo,
                preco=preco,
                quantidade=10.0,
                capacidade=50.0,
                orgao=30000 + chave,
                uasg=f"{150000 + chave:06d}",
            )
            registros[chave] = reg
            chave += 1
        # Estrato PECA: preco=2.0 (<= 0.5 * 100) e 2.0 * 50 = 100 (dentro de [66.7, 150]).
        for i in range(n_peca // grupos):
            reg = _registro_sintetico(
                chave,
                codigo=codigo,
                preco=2.0,
                quantidade=500.0,
                capacidade=50.0,
                orgao=40000 + chave,
                uasg=f"{160000 + chave:06d}",
            )
            registros[chave] = reg
            chave += 1
        # Estrato LOTE: quantidade=1 e preco=1500 (>= 10 * 100).
        for i in range(n_lote // grupos):
            reg = _registro_sintetico(
                chave,
                codigo=codigo,
                preco=1500.0,
                quantidade=1.0,
                capacidade=50.0,
                orgao=50000 + chave,
                uasg=f"{170000 + chave:06d}",
            )
            registros[chave] = reg
            chave += 1
        # Estrato atipico_sem_aviso: quantidade=5 (!= 1) e preco=500 (atípico acima sem aviso).
        for i in range(n_atipico // grupos):
            preco = 500.0 if i % 2 == 0 else 20.0
            reg = _registro_sintetico(
                chave,
                codigo=codigo,
                preco=preco,
                quantidade=5.0,
                capacidade=50.0,
                orgao=60000 + chave,
                uasg=f"{180000 + chave:06d}",
            )
            registros[chave] = reg
            chave += 1
    return registros, precos.tratar(registros)


# ---------- 1. Constantes, taxonomia e exclusões padrão ----------

def test_constantes_e_taxonomia_alinhadas_ao_protocolo():
    assert vu.ESTRATOS == ("peca", "lote", "atipico_sem_aviso", "controle")
    assert vu.PLANOS == {
        "enxuto": {"n0": 60, "controle": 60},
        "rigoroso": {"n0": 97, "controle": 100},
    }
    assert vu.CAUSAS == m13.CAUSAS_POSSIVEIS
    assert vu.CAUSAS == (
        "unidade",
        "digitação",
        "especificação",
        "quantidade",
        "preço real",
        "não deu para saber",
    )
    assert vu.INDISPONIVEL == "indisponível na fonte"
    assert vu.SUBTIPOS_UNIDADE == ("peca_em_embalagem", "lote_qtd_1", "outra_unidade")


def test_exclusoes_padrao_extrai_m13_e_aceita_adicionais_e_conferencia():
    padrao = vu.exclusoes_padrao()
    assert len(padrao["itens"]) == 56
    assert "0700140590042202500001" in padrao["itens"]
    assert "07001405900422025" in padrao["compras"]
    assert len(padrao["compras"]) == len({item[:17] for item in m13.CAUSAS})
    assert padrao["codigos"] == frozenset()

    registros, linhas = _construir_base_quatro_estratos(n_controle=40, n_peca=2, n_lote=2, n_atipico=2, grupos=2)
    extra = vu.exclusoes_padrao(
        itens_excluidos=["9999999999999999900001"],
        compras_excluidas=["88888888888888888"],
        codigos_excluidos=[12345],
        linhas_conferencia=linhas,
    )
    assert "9999999999999999900001" in extra["itens"]
    assert "88888888888888888" in extra["compras"]
    assert 12345 in extra["codigos"]
    # Selecionados por conferencia_dos_precos também entram em itens e compras.
    assert len(extra["itens"]) > 57
    assert len(extra["compras"]) > len(padrao["compras"]) + 1


# ---------- 2. Dimensionamento com FPC ----------

@pytest.mark.parametrize(
    "n_pop, n_alvo, usar_fpc, esperado_nh, esperado_res, esperado_censo",
    [
        (0, 60, True, 0, 0, True),
        (25, 60, True, 25, 0, True),
        (60, 60, True, 60, 0, True),
        (97, 97, True, 97, 0, True),
        (50, 60, False, 50, 0, True),
        (200, 97, True, 66, 14, False),
        (250, 97, True, 71, 15, False),
        (200, 60, True, 47, 10, False),
        (10000, 97, True, 97, 20, False),
        (10000, 60, False, 60, 12, False),
        (10000, 100, False, 100, 20, False),
        (65, 60, False, 60, 5, False),
    ],
)
def test_tamanho_do_estrato_valores_analiticos(n_pop, n_alvo, usar_fpc, esperado_nh, esperado_res, esperado_censo):
    res = vu.tamanho_do_estrato(n_pop, n_alvo, usar_fpc=usar_fpc)
    assert res["n_h"] == esperado_nh
    assert res["reserva"] == esperado_res
    assert res["censo"] is esperado_censo
    assert res["tetos_relaxados"] is esperado_censo


@pytest.mark.parametrize("n_pop, n_alvo", [(-1, 60), (10, 0), (10, -5), (True, 60), (10, False)])
def test_tamanho_do_estrato_rejeita_entradas_invalidas(n_pop, n_alvo):
    with pytest.raises(ValueError):
        vu.tamanho_do_estrato(n_pop, n_alvo)


# ---------- 3. Fórmulas analíticas: Wilson e Clopper-Pearson ----------

def test_intervalo_wilson_numeros_exatos_do_protocolo():
    inf_12, sup_12 = vu.intervalo_wilson(1, 12)
    assert inf_12 == pytest.approx(0.0149, abs=0.0002)
    assert sup_12 == pytest.approx(0.3539, abs=0.0002)

    inf_21, sup_21 = vu.intervalo_wilson(10, 21)
    assert inf_21 == pytest.approx(0.2834, abs=0.0002)
    assert sup_21 == pytest.approx(0.6763, abs=0.0002)

    inf_60, sup_60 = vu.intervalo_wilson(0, 60)
    assert inf_60 == 0.0 and sup_60 == pytest.approx(0.06017, abs=0.0001)

    inf_73, sup_73 = vu.intervalo_wilson(0, 73)
    assert inf_73 == 0.0 and sup_73 <= 0.05 and sup_73 == pytest.approx(0.04999, abs=0.0001)
    assert vu.intervalo_wilson(0, 72)[1] > 0.05

    inf_100, sup_100 = vu.intervalo_wilson(0, 100)
    assert inf_100 == 0.0 and sup_100 == pytest.approx(0.03699, abs=0.0001)

    assert vu.intervalo_wilson(0, 0) is None
    with pytest.raises(ValueError):
        vu.intervalo_wilson(-1, 10)
    with pytest.raises(ValueError):
        vu.intervalo_wilson(11, 10)


def test_limite_superior_binomial_exato_numeros_do_protocolo():
    assert vu.limite_superior_binomial_exato(0, 60) == pytest.approx(0.04870, abs=0.0001)
    assert vu.limite_superior_binomial_exato(0, 100) == pytest.approx(0.02951, abs=0.0001)
    assert vu.limite_superior_binomial_exato(1, 100) == pytest.approx(0.04656, abs=0.0001)
    assert vu.limite_superior_binomial_exato(10, 10) == 1.0
    assert vu.limite_superior_binomial_exato(0, 0) is None
    # Estabilidade numérica para n grande sem overflow.
    grande = vu.limite_superior_binomial_exato(5, 10000)
    assert 0.0008 < grande < 0.0012
    with pytest.raises(ValueError):
        vu.limite_superior_binomial_exato(11, 10)


# ---------- 4. Sorteio determinístico, tetos, censo e não mutação ----------

def test_preparar_amostra_deterministica_sem_mutar_entrada_e_independente_da_ordem():
    registros, linhas = _construir_base_quatro_estratos(n_controle=120, n_peca=6, n_lote=6, n_atipico=6, grupos=2)
    # Adiciona linhas inelegíveis: grupo < 20, preço zero, critério maior desconto, compra de m13.
    extras = [
        _registro_sintetico(9001, codigo=9999, preco=50.0),  # grupo com 1 preço (< 20)
        _registro_sintetico(9002, codigo=2000, preco=0.0),   # sem preço válido
        _registro_sintetico(9003, codigo=2000, preco=100.0, criterio="D"),  # maior desconto
        _registro_sintetico(
            9004,
            codigo=2000,
            preco=100.0,
            idCompraItem="0700140590042202500001",  # item exato de m13
        ),
        _registro_sintetico(
            9005,
            codigo=2000,
            preco=100.0,
            idCompraItem="0700140590042202500099",  # outra linha da mesma compra de m13
        ),
    ]
    for reg in extras:
        registros[reg["idItemCompra"]] = reg
    linhas_marcadas = precos.tratar(registros)
    linhas_sem_marca = [precos.normalizar(r) for r in reversed(list(registros.values()))]
    snapshot_linhas = copy.deepcopy(linhas_marcadas)
    snapshot_registros = copy.deepcopy(registros)

    r1 = vu.preparar_amostra(linhas_marcadas, semente=20261229, plano="enxuto", registros=registros)
    r2 = vu.preparar_amostra(linhas_sem_marca, semente=20261229, plano="enxuto", registros=registros)
    r3 = vu.preparar_amostra(linhas_marcadas, semente=20261230, plano="enxuto", registros=registros)

    assert linhas_marcadas == snapshot_linhas
    assert registros == snapshot_registros
    assert r1["ficha_leitor"] == r2["ficha_leitor"]
    assert r1["ficha_reserva"] == r2["ficha_reserva"]
    assert r1["gabarito"] == r2["gabarito"]
    assert [f["id_amostra"] for f in r1["ficha_leitor"]] == [
        f"AMOSTRA-{i:03d}" for i in range(1, len(r1["ficha_leitor"]) + 1)
    ]
    # Semente distinta muda ordem/seleção.
    assert [r1["gabarito"][k]["registro"] for k in r1["gabarito"]] != [
        r3["gabarito"][k]["registro"] for k in r3["gabarito"]
    ]
    # Excluídos de contaminação e inelegíveis não entram na população elegível.
    registros_no_gabarito = {v["registro"] for v in r1["gabarito"].values()}
    assert registros_no_gabarito.isdisjoint({9001, 9002, 9003, 9004, 9005})
    assert r1["excluidos_por_motivo"]["item_excluido"] == 1
    assert r1["excluidos_por_motivo"]["compra_excluida"] == 1
    assert r1["excluidos_por_motivo"]["grupo_abaixo_do_minimo"] == 1
    assert r1["excluidos_por_motivo"]["nao_comparavel"] == 2


def test_tetos_por_compra_orgao_com_fallback_tipado_e_grupo_e_censo_relaxado():
    # Cria 300 itens de controle em 15 grupos (20 por grupo, 15 * 6 = 90 >= 72) com vários órgãos e fallbacks.
    registros: dict[int, dict] = {}
    chave = 1
    for g in range(15):
        codigo = 3000 + g
        for i in range(20):
            # Testa orgao=0 (deve usar ("orgao", "0"), não cair para uasg!),
            # orgao=None com uasg, e orgao=None com uasg=None (cai para compra).
            if i < 4:
                orgao, uasg = 0, f"{200000 + chave:06d}"
            elif i < 8:
                orgao, uasg = None, f"UASG-{g}"
            elif i < 12:
                orgao, uasg = None, None
            else:
                orgao, uasg = 70000 + g * 100 + i, f"{300000 + chave:06d}"
            # Duas linhas compartilham a mesma compra no índice 16 e 17.
            compra_seq = 50000 + g if i in (16, 17) else chave
            registros[chave] = _registro_sintetico(
                chave,
                codigo=codigo,
                compra_seq=compra_seq,
                preco=98.0 + (i % 5),
                orgao=orgao,
                uasg=uasg,
            )
            chave += 1
    # Em PECA (N=4 <= 60 -> censo), todos compartilham o mesmo órgão e mesma compra: tetos são relaxados.
    for i in range(4):
        registros[chave] = _registro_sintetico(
            chave,
            codigo=3000,
            compra_seq=88888,
            preco=2.0,
            quantidade=500.0,
            capacidade=50.0,
            orgao=99999,
            uasg="999999",
        )
        chave += 1

    linhas = precos.tratar(registros)
    res = vu.preparar_amostra(linhas, semente=20261229, plano="enxuto", registros=registros)

    # Censo em PECA: todos os 4 entram mesmo na mesma compra e mesmo órgão, sem reserva.
    dim_peca = res["dimensionamento"]["peca"]
    assert dim_peca["censo"] is True
    assert dim_peca["tetos_relaxados"] is True
    assert dim_peca["selecionados"] == 4
    assert dim_peca["reserva_selecionada"] == 0

    # Amostra em controle (N=300 > 60): n_h=60, reserva=12, tetos rigorosos sobre ativos + reserva.
    dim_ctrl = res["dimensionamento"]["controle"]
    assert dim_ctrl["censo"] is False
    assert dim_ctrl["tetos_relaxados"] is False
    assert dim_ctrl["n_h"] == 60
    assert dim_ctrl["selecionados"] == 60
    assert dim_ctrl["reserva_selecionada"] == 12

    por_reg = {l["registro"]: l for l in linhas}
    ctrl_ids = [k for k, v in res["gabarito"].items() if v["estrato"] == "controle"]
    ctrl_res_ids = [k for k, v in res["gabarito_reserva"].items() if v["estrato"] == "controle"]
    assert all(k.startswith("RESERVA-controle-") for k in ctrl_res_ids)

    todos_ctrl = [por_reg[res["gabarito"][k]["registro"]] for k in ctrl_ids] + [
        por_reg[res["gabarito_reserva"][k]["registro"]] for k in ctrl_res_ids
    ]
    # Máx 1 por compra
    compras = [l["compra"] for l in todos_ctrl]
    assert len(compras) == len(set(compras))
    # Máx 2 por chave de órgão (incluindo orgao=0 como ("orgao", "0")!)
    from collections import Counter

    chaves_orgao = [vu.chave_de_orgao(l)[0] for l in todos_ctrl]
    assert max(Counter(chaves_orgao).values()) <= 2
    assert Counter(chaves_orgao)[("orgao", "0")] <= 2
    # Máx max(2, ceil(0.10 * 60)) = 6 por (codigo, unidade)
    grupos_ctrl = Counter((l["codigo"], l["unidade"]) for l in todos_ctrl)
    assert max(grupos_ctrl.values()) <= 6
    # Contagem de fallbacks registrada
    assert res["fallbacks_de_orgao"]["populacao"]["orgao"] > 0
    assert res["fallbacks_de_orgao"]["populacao"]["uasg"] > 0
    assert res["fallbacks_de_orgao"]["populacao"]["compra"] > 0


def test_tetos_nao_sao_relaxados_silenciosamente_quando_grupos_sao_insuficientes():
    # 5 grupos * teto 6 por grupo = máximo 30 selecionáveis (< n_h=60), mesmo com N=125 > 60.
    registros: dict[int, dict] = {}
    chave = 1
    for g in range(5):
        for i in range(25):
            registros[chave] = _registro_sintetico(
                chave,
                codigo=4000 + g,
                preco=98.0 + (i % 5),
                orgao=80000 + chave,
                uasg=f"{400000 + chave:06d}",
            )
            chave += 1
    linhas = precos.tratar(registros)
    res = vu.preparar_amostra(linhas, semente=20261229, plano="enxuto", registros=registros)
    dim = res["dimensionamento"]["controle"]
    assert dim["censo"] is False
    assert dim["tetos_relaxados"] is False
    assert dim["n_h"] == 60
    assert dim["selecionados"] == 30
    assert dim["reserva_selecionada"] == 0
    assert dim["concentracao_titulares"]["max_por_grupo"] == 6


def test_preparar_amostra_plano_rigoroso_sem_passar_registros_e_validacoes_de_entrada():
    registros, linhas = _construir_base_quatro_estratos(n_controle=120, n_peca=2, n_lote=2, n_atipico=2, grupos=2)
    # Sem passar `registros`: deve funcionar normalmente usando SEM_CADASTRO.
    res = vu.preparar_amostra(linhas, semente=20261229, plano="rigoroso")
    assert res["plano"] == "rigoroso"
    assert res["dimensionamento"]["controle"]["n_h"] == 100
    assert len(res["ficha_leitor"]) > 0

    with pytest.raises(ValueError, match="Plano"):
        vu.preparar_amostra(linhas, semente=20261229, plano="inexistente")
    with pytest.raises(ValueError, match="semente"):
        vu.preparar_amostra(linhas, semente=True)
    with pytest.raises(ValueError, match="duplicados"):
        vu.preparar_amostra([linhas[0], dict(linhas[0])], semente=20261229)


# ---------- 5. Cegamento estrito e sanitização LGPD em 4 etapas ----------

def test_cegamento_estrito_e_sanitizacao_lgpd_4_etapas():
    cnpj_alfa = ficticio.cnpj("12ABC34501DE")
    # 40 controle / 2 grupos = 20 + 1 peca + 1 lote + 1 atipico = 23 (>= 20) por grupo, todos em censo (<= 60).
    registros, _ = _construir_base_quatro_estratos(n_controle=40, n_peca=2, n_lote=2, n_atipico=2, grupos=2)
    # Injeta fornecedores mascarados (PF, MEI, SLU, retirado) e textos contaminados em vários campos.
    registros[1]["niFornecedor"] = ficticio.SLU
    registros[1]["nomeFornecedor"] = ficticio.NOMES_SECRETOS["slu"]
    registros[1]["marca"] = "RESERVADA"  # palavra do nome mascarado -> omitida por marca_identifica

    registros[2]["niFornecedor"] = ficticio.MEI
    registros[2]["nomeFornecedor"] = f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}"
    registros[2]["marca"] = f"Marca {cnpj_alfa.lower()} ok"

    registros[3]["niFornecedor"] = ficticio.CPF
    registros[3]["nomeFornecedor"] = ficticio.NOMES_SECRETOS["pf"]
    registros[3]["marca"] = "Marca 000 111 222 33"

    registros[4]["niFornecedor"] = ficticio.INDUSTRIA
    registros[4]["nomeFornecedor"] = "INDUSTRIA EXEMPLO S.A."
    registros[4]["marca"] = "MARCA COMUM"

    cpf_fmt = ".".join(("000", "111", "222")) + "-33"
    linhas = precos.tratar(registros)
    originais = {
        registros[1]["idCompraItem"]: {
            "descricaoDetalhadaItem": f"Caneta azul CPF {cpf_fmt} e raiz 66.777.888 e {cnpj_alfa}",
            "objetoCompra": f"Aquisicao via {ficticio.NOMES_SECRETOS['mei']} em lote",
            "original_modulo": m13.MODULO_CONTRATACOES,
            "original_descricao": f"Item com CNPJ {ficticio.MEI} e 12.abc.345",
            "original_unidade": "CX",
            "original_quantidade": 10.0,
            "original_valor_unitario_estimado": 105.0,
            "original_quantidade_resultado": 10.0,
            "original_valor_unitario_resultado": 98.0,
            "original_valor_total_resultado": 980.0,
            "original_situacao": "Homologado",
            "link_pncp": "https://pncp.gov.br/app/editais/00394452000103/2026/19688",
        },
        registros[4]["idCompraItem"]: {
            "descricaoDetalhadaItem": "Caneta neutra",
            "objetoCompra": "Compra com link invalido",
            "link_pncp": "javascript:alert(1)",
            "link_compras_gov_br": "https://evil.example/compra",
        },
    }
    pedidos = retiradas.Retiradas(raizes=frozenset({"22333444"}), registros=frozenset({4}), pedidos=1)
    res = vu.preparar_amostra(
        linhas,
        semente=20261229,
        plano="enxuto",
        cadastro=ficticio.cadastro(),
        retiradas=pedidos,
        originais=originais,
        registros=registros,
    )

    campos_proibidos = {
        "grupo_q1", "grupo_q3", "razao_para_a_mediana", "direcao",
        "unidade_a_conferir", "motivo_da_unidade", "valor_atipico", "estrato",
        "registro", "item", "compra",
        "fornecedor_nome", "fornecedor_documento", "fornecedor_classe", "fornecedor_ressalva",
        "niFornecedor", "nomeFornecedor", "marca_omitida", "orgao", "uasg",
    }
    for ficha in res["ficha_leitor"]:
        assert set(ficha.keys()) == set(vu.CAMPOS_FICHA_LEITOR)
        assert campos_proibidos.isdisjoint(ficha.keys())

    # Gabarito tem os campos obrigatórios separados por id_amostra.
    for id_amostra, gab in res["gabarito"].items():
        assert set(gab.keys()) == {
            "registro", "item", "compra", "estrato",
            "unidade_a_conferir", "motivo_da_unidade", "valor_atipico",
            "acima_da_mediana", "quantidade_maior_que_1",
        }

    serializado = json.dumps(res["ficha_leitor"], ensure_ascii=False).upper()
    for segredo in (
        "RESERVADA",
        "BELTRANO",
        "FULANA",
        cpf_fmt,
        "00011122233",
        "000 111 222 33",
        "66.777.888",
        ficticio.MEI,
        cnpj_alfa,
        "12.ABC.345",
        "INDUSTRIA EXEMPLO",
    ):
        assert segredo not in serializado

    # Confere campos do registro 1 (redigidos e com link PNCP válido preservado) e registro 4 (retirado e URLs bloqueadas).
    por_reg_ficha = {res["gabarito"][f["id_amostra"]]["registro"]: f for f in res["ficha_leitor"]}
    f1 = por_reg_ficha[1]
    assert f1["marca"] is None
    assert "[omitido]" in f1["descricao_na_pesquisa_de_precos"]
    assert f1["objeto_da_compra"] == "[omitido]"
    assert "[omitido]" in f1["original_descricao"]
    assert f1["original_quantidade_resultado"] == 10.0
    assert f1["link_pncp"] == "https://pncp.gov.br/app/editais/00394452000103/2026/19688"

    f4 = por_reg_ficha[4]
    assert f4["marca"] is None  # registro retirado perde qualquer marca
    assert f4["link_pncp"] is None
    assert f4["link_compras_gov_br"] is None

    # Conferência de histórico de retiradas: omitir pedido já registrado falha.
    with pytest.raises(retiradas.RetiradasInvalidas):
        vu.preparar_amostra(
            linhas,
            semente=20261229,
            plano="enxuto",
            cadastro=ficticio.cadastro(),
            retiradas=retiradas.NENHUMA,
            registros=registros,
        )


def test_varredura_bloqueante_guarda_levanta_excecao_sem_vazar_segredo():
    guarda = fornecedores.Guarda(
        nomes_mascarados=["BELTRANO OCULTO DE EXEMPLO"],
        documentos_mascarados=[(ficticio.MEI, m16.CNPJ_NUMERICO)],
        raizes_retiradas=["12ABC345"],
    )
    cpf_fmt = ".".join(("000", "111", "222")) + "-33"
    ficha_base = [{campo: None for campo in vu.CAMPOS_FICHA_LEITOR} | {"id_amostra": "AMOSTRA-001"}]

    for valor_vazado in (
        "texto com BELTRANO OCULTO DE EXEMPLO aqui",
        f"doc {ficticio.MEI}",
        "raiz 66.777.888 no campo",
        "raiz alfanumerica 12.abc.345 no texto",
        f"cpf {cpf_fmt} vazado",
    ):
        ficha = [dict(ficha_base[0], unidade=valor_vazado)]
        with pytest.raises(vu.DadoProtegidoNaFicha) as erro:
            vu.verificar_ficha_lgpd(ficha, guarda)
        mensagem = str(erro.value).upper()
        assert "BELTRANO" not in mensagem
        assert ficticio.MEI not in mensagem
        assert "66.777.888" not in mensagem
        assert "12.ABC.345" not in mensagem
        assert cpf_fmt not in mensagem

    # Campo textual livre com CNPJ alfanumérico não redigido também é bloqueado pela varredura.
    cnpj_alfa = ficticio.cnpj("98XYZ76501AB")
    with pytest.raises(vu.DadoProtegidoNaFicha):
        vu.verificar_ficha_lgpd([dict(ficha_base[0], objeto_da_compra=f"Fornecedor {cnpj_alfa}")], fornecedores.Guarda())

    # Campo proibido de cegamento também é bloqueado.
    with pytest.raises(vu.DadoProtegidoNaFicha):
        vu.verificar_ficha_lgpd([dict(ficha_base[0], unidade_a_conferir=True)], fornecedores.Guarda())

    # Também bloqueia dentro de preparar_amostra se dado protegido escapar por campo não redigido (ex.: unidade).
    registros, _ = _construir_base_quatro_estratos(n_controle=24, n_peca=0, n_lote=0, n_atipico=0, grupos=1)
    for r in registros.values():
        r["siglaUnidadeFornecimento"] = "UN-66.777.888"
        r["capacidadeUnidadeFornecimento"] = 0.0
        r["siglaUnidadeMedida"] = None
    registros[1]["niFornecedor"] = ficticio.MEI
    registros[1]["nomeFornecedor"] = f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}"
    linhas = precos.tratar(registros)
    with pytest.raises(vu.DadoProtegidoNaFicha):
        vu.preparar_amostra(linhas, semente=20261229, cadastro=ficticio.cadastro(), registros=registros)


@pytest.mark.parametrize("cpf", [
    "123.456.789 - 09", "123.456.789–09", "123. 456. 789-09", "123.456.789/09", "123456789-09", "123456789/09", "123456789–09",
    "123.456.789" + "-09", "12345678909", "123 456 789 09"])
def test_cpf_com_qualquer_separador_e_redigido_e_barrado_na_varredura(cpf):
    assert vu.redigir_texto(f"CPF {cpf}") == "CPF [omitido]"
    assert vu.redigir_texto(f"Entregar a {cpf}, no local") == "Entregar a [omitido], no local"
    ficha = {campo: None for campo in vu.CAMPOS_FICHA_LEITOR} | {"id_amostra": "AMOSTRA-001"}
    for campo in ("objeto_da_compra", "unidade"):  # texto livre e campo que não passa pela redação
        with pytest.raises(vu.DadoProtegidoNaFicha) as erro:
            vu.verificar_ficha_lgpd([dict(ficha, **{campo: f"CPF {cpf}"})], fornecedores.Guarda())
        assert cpf not in str(erro.value)


@pytest.mark.parametrize("texto", [
    "R$ 123.456.789,09", "R$ 123.456.789,00", "Entrega em 2026-11-30", "Pregao 123/2026", "Telefone 3333-4444", "PNEU 175/70 R13",
    "CAIXA 1.000 UN"])
def test_redacao_preserva_numero_que_nao_e_documento(texto):
    assert vu.redigir_texto(texto) == texto
    ficha = {campo: None for campo in vu.CAMPOS_FICHA_LEITOR} | {"id_amostra": "AMOSTRA-001", "objeto_da_compra": texto}
    vu.verificar_ficha_lgpd([ficha], fornecedores.Guarda())


def test_cnpj_inteiro_e_redigido_como_um_documento_so():
    assert vu.redigir_texto("CNPJ 33.444.555/0001-81") == "CNPJ [omitido]"


# ---------- 6. Recusa de gravação em pasta versionada ----------

def test_gravar_artefatos_locais_recusa_pasta_versionada_e_grava_em_tmp_com_lf(tmp_path, monkeypatch):
    registros, linhas = _construir_base_quatro_estratos(n_controle=24, n_peca=2, n_lote=2, n_atipico=2, grupos=1)
    res = vu.preparar_amostra(linhas, semente=20261229, plano="enxuto", registros=registros)

    # Pasta dentro do repositório fora de dados/ é recusada.
    with pytest.raises(ValueError, match="versionada"):
        vu.gravar_artefatos_locais(comum.PASTA_RESULTADOS / "proibido", res)

    # Outro repositório git (com .git) também é recusado.
    outro_repo = tmp_path / "repo"
    (outro_repo / ".git").mkdir(parents=True)
    with pytest.raises(ValueError, match="versionada"):
        vu.gravar_artefatos_locais(outro_repo / "sub", res)

    # Pasta fora de repositório (tmp_path) grava os 4 JSONs em UTF-8 LF puro.
    saida = tmp_path / "local"
    caminhos = vu.gravar_artefatos_locais(saida, res)
    assert set(caminhos.keys()) == {"ficha_leitor", "ficha_reserva", "gabarito", "metadados"}
    for caminho in caminhos.values():
        bruto = caminho.read_bytes()
        assert b"\r\n" not in bruto
        assert bruto.endswith(b"\n")
        json.loads(bruto.decode("utf-8"))

    # Dentro de PASTA_DADOS simulada também é aceito.
    falsa_raiz = tmp_path / "proj"
    (falsa_raiz / ".git").mkdir(parents=True)
    monkeypatch.setattr(comum, "PASTA_DADOS", falsa_raiz / "dados")
    caminhos_dados = vu.gravar_artefatos_locais(falsa_raiz / "dados" / "validacao", res)
    assert caminhos_dados["ficha_leitor"].exists()


# ---------- 7. Apuração estatística, Kappa, estratificação e portões ----------

def _montar_gabarito_e_leituras(
    especificacao: dict[str, list[tuple[tuple[str, str | None], tuple[str, str | None], tuple[str, str | None] | None, dict]]],
):
    """Constrói gabarito, leituras_a, leituras_b e adjudicacoes a partir de tuplas por estrato."""
    gabarito, a, b, adj = {}, {}, {}, {}
    idx = 1
    for estrato, itens in especificacao.items():
        for (ca, sa), (cb, sb), cf, flags in itens:
            id_a = f"AMOSTRA-{idx:03d}"
            gabarito[id_a] = {
                "registro": idx,
                "item": f"99000105900001202{idx:05d}",
                "compra": "99000105900001202",
                "estrato": estrato,
                "unidade_a_conferir": estrato in ("peca", "lote"),
                "motivo_da_unidade": precos.PECA if estrato == "peca" else precos.LOTE if estrato == "lote" else None,
                "valor_atipico": estrato == "atipico_sem_aviso",
                "acima_da_mediana": flags.get("acima_da_mediana", estrato != "peca"),
                "quantidade_maior_que_1": flags.get("quantidade_maior_que_1", estrato != "lote"),
            }
            a[id_a] = {"causa": ca, "subtipo": sa}
            b[id_a] = {"causa": cb, "subtipo": sb}
            if cf is not None:
                adj[id_a] = {"causa": cf[0], "subtipo": cf[1], "justificativa_curta": "SEGREDO INDIVIDUAL"}
            idx += 1
    return gabarito, a, b, adj


def test_apuracao_valida_taxonomia_subtipos_cobertura_e_adjudicacao():
    g, a, b, adj = _montar_gabarito_e_leituras({
        "peca": [(("unidade", "peca_em_embalagem"), ("unidade", "peca_em_embalagem"), None, {})],
        "lote": [(("unidade", "lote_qtd_1"), ("unidade", "lote_qtd_1"), None, {})],
        "atipico_sem_aviso": [(("preço real", None), ("preço real", None), None, {})],
        "controle": [(("preço real", None), ("preço real", None), None, {})],
    })
    pop = {"peca": 10, "lote": 10, "atipico_sem_aviso": 10, "controle": 100}

    # Causa fora da lista
    a_bad = copy.deepcopy(a)
    a_bad["AMOSTRA-001"] = {"causa": "invalida", "subtipo": None}
    with pytest.raises(ValueError, match="(?i)causa"):
        vu.apurar_validacao(a_bad, b, adj, g, pop)

    # unidade sem subtipo
    a_sem_sub = copy.deepcopy(a)
    a_sem_sub["AMOSTRA-001"] = {"causa": "unidade", "subtipo": None}
    with pytest.raises(ValueError, match="(?i)subtipo"):
        vu.apurar_validacao(a_sem_sub, b, adj, g, pop)

    # não-unidade com subtipo preenchido
    a_com_sub = copy.deepcopy(a)
    a_com_sub["AMOSTRA-003"] = {"causa": "preço real", "subtipo": "lote_qtd_1"}
    with pytest.raises(ValueError, match="(?i)subtipo"):
        vu.apurar_validacao(a_com_sub, b, adj, g, pop)

    # Cobertura incompleta
    a_falta = {k: v for k, v in a.items() if k != "AMOSTRA-004"}
    with pytest.raises(ValueError, match="cobertura"):
        vu.apurar_validacao(a_falta, b, adj, g, pop)

    # Divergência de causa sem adjudicação
    b_div = copy.deepcopy(b)
    b_div["AMOSTRA-003"] = {"causa": "digitação", "subtipo": None}
    with pytest.raises(ValueError, match="adjudica"):
        vu.apurar_validacao(a, b_div, {}, g, pop)

    # Divergência apenas de subtipo em "unidade" também exige adjudicação!
    b_sub = copy.deepcopy(b)
    b_sub["AMOSTRA-001"] = {"causa": "unidade", "subtipo": "outra_unidade"}
    with pytest.raises(ValueError, match="adjudica"):
        vu.apurar_validacao(a, b_sub, {}, g, pop)

    # Aceita formato causa_final / subtipo_final na adjudicação.
    res_sufixo = vu.apurar_validacao(
        a,
        b_sub,
        {"AMOSTRA-001": {"causa_final": "unidade", "subtipo_final": "peca_em_embalagem"}},
        g,
        pop,
    )
    assert res_sufixo["por_estrato"]["peca"]["por_subtipo_unidade"]["peca_em_embalagem"] == 1


def test_kappa_binario_conclusivos_3x3_6x6_subtipos_e_degenerado():
    # 12 pares disponíveis + 1 indisponível na fonte:
    # - 5 (unidade/peca, unidade/peca)
    # - 1 (unidade/peca, unidade/outra_unidade) -> acordo no 2x2 e 6x6, desacordo no subtipo 3x3!
    # - 4 (preço real, preço real)
    # - 1 (unidade/lote_qtd_1, não deu para saber) -> desacordo no 2x2 principal, removido no 2x2 conclusivos!
    # - 1 (não deu para saber, especificação) -> acordo em "nao_unidade" no 2x2 principal, desacordo no 3x3 e 6x6!
    # - 1 (indisponível, indisponível) -> excluído do kappa.
    pares = [
        *[((vu.CAUSAS[0], "peca_em_embalagem"), (vu.CAUSAS[0], "peca_em_embalagem"), None, {}) for _ in range(5)],
        ((vu.CAUSAS[0], "peca_em_embalagem"), (vu.CAUSAS[0], "outra_unidade"), (vu.CAUSAS[0], "peca_em_embalagem"), {}),
        *[((vu.CAUSAS[4], None), (vu.CAUSAS[4], None), None, {}) for _ in range(4)],
        ((vu.CAUSAS[0], "lote_qtd_1"), ("não deu para saber", None), ("não deu para saber", None), {}),
        (("não deu para saber", None), ("especificação", None), ("especificação", None), {}),
        ((vu.INDISPONIVEL, None), (vu.INDISPONIVEL, None), None, {}),
    ]
    g, a, b, adj = _montar_gabarito_e_leituras({"peca": pares[:6], "lote": pares[6:8], "atipico_sem_aviso": pares[8:11], "controle": pares[11:]})
    pop = {"peca": 20, "lote": 20, "atipico_sem_aviso": 20, "controle": 20}
    res = vu.apurar_validacao(a, b, adj, g, pop)
    conc = res["concordancia"]

    # Binário principal 2x2 (n=12):
    # A: 7 unidade, 5 nao_unidade; B: 6 unidade, 6 nao_unidade; acordos = 6 + 5 = 11.
    # po = 11/12; pe = (7/12)*(6/12) + (5/12)*(6/12) = 72/144 = 0.5; kappa = (11/12 - 0.5)/0.5 = 5/6.
    bin_p = conc["binario_principal"]
    assert bin_p["n"] == 12 and bin_p["acordos"] == 11
    assert bin_p["concordancia_bruta"] == pytest.approx(11 / 12)
    assert bin_p["kappa"] == pytest.approx(5 / 6)

    # Binário conclusivos (remove 2 pares com "não deu para saber" -> n=10, 6 unidade + 4 preço real, acordo perfeito).
    bin_c = conc["binario_conclusivos"]
    assert bin_c["n"] == 10
    assert bin_c["pares_removidos_inconclusivos"] == 2
    assert bin_c["kappa"] == pytest.approx(1.0)

    # 3x3 (n=12): acordos = 6 (unidade) + 4 (outra_causa) = 10.
    t3 = conc["tres_por_tres"]
    assert t3["n"] == 12 and t3["acordos"] == 10

    # 6x6 (n=12): unidade com subtipo distinto CONTA como acordo -> 6 + 4 = 10 acordos.
    t6 = conc["seis_por_seis"]
    assert t6["n"] == 12 and t6["acordos"] == 10
    assert t6["matriz"]["unidade"]["unidade"] == 6
    assert t6["matriz"]["unidade"]["não deu para saber"] == 1

    # Subtipos 3x3 (n=6 < 10 -> kappa=None, mas concordância bruta = 5/6 e matriz 3x3 presentes).
    sub = conc["subtipos_unidade"]
    assert sub["n"] == 6 and sub["acordos"] == 5
    assert sub["concordancia_bruta"] == pytest.approx(5 / 6)
    assert sub["kappa"] is None
    assert sub["matriz"]["peca_em_embalagem"]["outra_unidade"] == 1

    # Caso degenerado p_e == 1.0 (todos na mesma categoria): sem ZeroDivisionError, kappa=None.
    g_deg, a_deg, b_deg, adj_deg = _montar_gabarito_e_leituras({
        "peca": [(("unidade", "peca_em_embalagem"), ("unidade", "peca_em_embalagem"), None, {}) for _ in range(4)],
        "lote": [],
        "atipico_sem_aviso": [],
        "controle": [],
    })
    res_deg = vu.apurar_validacao(a_deg, b_deg, adj_deg, g_deg, {"peca": 4, "lote": 0, "atipico_sem_aviso": 0, "controle": 0})
    assert res_deg["concordancia"]["binario_principal"]["kappa"] is None
    assert res_deg["concordancia"]["binario_principal"]["degenerado"] is True
    assert res_deg["portoes_de_decisao"]["pausar_metodo"] is True


def test_estimadores_estratificados_variancia_fpc_ep_zero_e_wilson_nef():
    # 1. Caso geral 0 < theta < 1 com EP > 0 e um estrato em censo (contribuição zero na variância).
    # PECA: N=10, n=10 (censo!), k_indevido=1 -> p1=0.1, f1=1 -> v1=0.
    # LOTE: N=30, n=10, k_indevido=2 -> p2=0.2, f2=1/3 -> W1=0.25, W2=0.75.
    # theta_marcados = 0.25*0.1 + 0.75*0.2 = 0.175.
    # var_marcados = 0 + (0.75^2) * (1 - 10/30) * (0.2 * 0.8) / 9 = 0.5625 * (2/3) * 0.16 / 9 = 0.0066666667.
    # ep = sqrt(0.0066666667) = 0.081649658...
    # ATIPICO: N=60, n=10, k_unidade=5 -> q3=0.5.
    # CONTROLE: N=100, n=10, k_unidade=0 -> q4=0.0.
    # Prevalência na carga (N_total = 200):
    # q1 = 1 - 0.1 = 0.9 (W=10/200=0.05), q2 = 1 - 0.2 = 0.8 (W=30/200=0.15),
    # q3 = 0.5 (W=60/200=0.30), q4 = 0.0 (W=100/200=0.50).
    # q_carga = 0.05*0.9 + 0.15*0.8 + 0.30*0.5 + 0.50*0.0 = 0.045 + 0.12 + 0.15 = 0.315!
    u_p = (("unidade", "peca_em_embalagem"), ("unidade", "peca_em_embalagem"), None, {})
    u_l = (("unidade", "lote_qtd_1"), ("unidade", "lote_qtd_1"), None, {})
    u_o = (("unidade", "outra_unidade"), ("unidade", "outra_unidade"), None, {})
    esp = (("especificação", None), ("especificação", None), None, {})
    real = (("preço real", None), ("preço real", None), None, {})

    g, a, b, adj = _montar_gabarito_e_leituras({
        "peca": [u_p] * 9 + [esp],
        "lote": [u_l] * 8 + [esp] * 2,
        "atipico_sem_aviso": [u_o] * 5 + [real] * 5,
        "controle": [real] * 10,
    })
    pop = {"peca": 10, "lote": 30, "atipico_sem_aviso": 60, "controle": 100}
    res = vu.apurar_validacao(a, b, adj, g, pop)

    marc = res["estimadores_estratificados"]["aviso_indevido_marcados"]
    assert marc["estimativa"] == pytest.approx(0.175)
    var_esp = (0.75 ** 2) * (1 - 10 / 30) * (0.2 * 0.8) / 9
    assert marc["variancia"] == pytest.approx(var_esp)
    assert marc["ep"] == pytest.approx(math.sqrt(var_esp))
    assert marc["metodo_ic"] == "logito"
    logit_t = math.log(0.175 / 0.825)
    delta = 1.96 * math.sqrt(var_esp) / (0.175 * 0.825)
    assert marc["ic_95"][0] == pytest.approx(1 / (1 + math.exp(-(logit_t - delta))))
    assert marc["ic_95"][1] == pytest.approx(1 / (1 + math.exp(-(logit_t + delta))))

    carga = res["estimadores_estratificados"]["prevalencia_unidade_carga"]
    assert carga["estimativa"] == pytest.approx(0.315)
    var_carga = (
        0.0
        + (0.15 ** 2) * (1 - 10 / 30) * (0.8 * 0.2) / 9
        + (0.30 ** 2) * (1 - 10 / 60) * (0.5 * 0.5) / 9
        + 0.0
    )
    assert carga["variancia"] == pytest.approx(var_carga)

    # 2. Caso EP == 0 com 0 < theta < 1 (estrato 1 todo 0%, estrato 2 todo 100%) -> ponto degenerado [theta, theta].
    g2, a2, b2, adj2 = _montar_gabarito_e_leituras({
        "peca": [u_p] * 10,     # indevido = 0.0
        "lote": [esp] * 10,     # indevido = 1.0
        "atipico_sem_aviso": [real] * 10,
        "controle": [real] * 10,
    })
    res2 = vu.apurar_validacao(a2, b2, adj2, g2, {"peca": 50, "lote": 50, "atipico_sem_aviso": 50, "controle": 50})
    m2 = res2["estimadores_estratificados"]["aviso_indevido_marcados"]
    assert m2["estimativa"] == pytest.approx(0.5)
    assert m2["ep"] == 0.0
    assert m2["metodo_ic"] == "ponto_degenerado"
    assert m2["ic_95"] == (0.5, 0.5)

    # 3. Caso theta == 0 e theta == 1 com f_h < 1 -> Wilson com n_ef (inclusive 3 estratos iguais 1/3 para testar ponto flutuante!).
    g3, a3, b3, adj3 = _montar_gabarito_e_leituras({
        "peca": [u_p] * 10,
        "lote": [u_l] * 10,
        "atipico_sem_aviso": [u_o] * 10,
        "controle": [],
    })
    res3 = vu.apurar_validacao(a3, b3, adj3, g3, {"peca": 30, "lote": 30, "atipico_sem_aviso": 30, "controle": 0})
    m3 = res3["estimadores_estratificados"]["aviso_indevido_marcados"]
    # W1 = W2 = 0.5, f1 = f2 = 1/3, n1 = n2 = 10 -> denom = 2 * 0.25 * (2/3) / 10 = 1/30 -> n_ef = 30.0.
    assert m3["estimativa"] == 0.0
    assert m3["metodo_ic"] == "wilson_n_ef"
    assert m3["n_ef"] == pytest.approx(30.0)
    assert m3["ic_95"] == pytest.approx(vu.intervalo_wilson(0, 30))

    c3 = res3["estimadores_estratificados"]["prevalencia_unidade_carga"]
    # Todos os 3 estratos com 100% unidade (W = 1/3 cada) -> theta exato = 1.0, Wilson com n_ef = 45.0!
    assert c3["estimativa"] == 1.0
    assert c3["metodo_ic"] == "wilson_n_ef"
    assert c3["n_ef"] == pytest.approx(45.0)
    assert c3["ic_95"][1] == 1.0 and c3["ic_95"][0] == pytest.approx(vu.intervalo_wilson(45, 45)[0])


def test_portoes_de_decisao_manter_sensivel_recalibrar_estudar_e_pausar():
    u_p = (("unidade", "peca_em_embalagem"), ("unidade", "peca_em_embalagem"), None, {})
    u_l = (("unidade", "lote_qtd_1"), ("unidade", "lote_qtd_1"), None, {})
    u_o = (("unidade", "outra_unidade"), ("unidade", "outra_unidade"), None, {"acima_da_mediana": True, "quantidade_maior_que_1": True})
    esp = (("especificação", None), ("especificação", None), None, {})
    real = (("preço real", None), ("preço real", None), None, {})
    inc = (("não deu para saber", None), ("não deu para saber", None), None, {})

    # Cenário A: aprovação limpa (enxuto: 2/60 em PECA/LOTE -> 3,3%, Wilson sup ~11,4% < 15%; controle 0/60 -> 4,87% <= 5%).
    g, a, b, adj = _montar_gabarito_e_leituras({
        "peca": [u_p] * 58 + [esp] * 2,
        "lote": [u_l] * 58 + [esp] * 2,
        "atipico_sem_aviso": [u_o] * 12 + [real] * 48,  # 12/60 = 20% exato -> NÃO excede 20%
        "controle": [real] * 60,
    })
    pop = {"peca": 200, "lote": 200, "atipico_sem_aviso": 300, "controle": 5000}
    res = vu.apurar_validacao(a, b, adj, g, pop)
    p = res["portoes_de_decisao"]
    assert p["manter_regra"] is True
    assert p["sensivel_a_inconclusivos"] is False
    assert p["recalibrar"] is False
    assert p["estudar_qtd_maior_1_acima_mediana"] is False
    assert p["pausar_metodo"] is False
    # Sem texto individual, id_amostra ou justificativa no retorno.
    texto_saida = json.dumps(res, ensure_ascii=False)
    assert "AMOSTRA-" not in texto_saida
    assert "SEGREDO INDIVIDUAL" not in texto_saida
    assert "99000105900001202" not in texto_saida

    # Critério conservador de Wilson no controle exige n >= 73 com k=0 (n=60 falha).
    res_wilson = vu.apurar_validacao(a, b, adj, g, pop, criterio_controle="wilson")
    assert res_wilson["portoes_de_decisao"]["manter_regra"] is False

    # Cenário B: sensível a inconclusivos (controle 0/60 + 1 inconclusivo -> principal 4,87% <= 5%, pior caso 1/61 > 5%).
    g_s, a_s, b_s, adj_s = _montar_gabarito_e_leituras({
        "peca": [u_p] * 60,
        "lote": [u_l] * 60,
        "atipico_sem_aviso": [real] * 60,
        "controle": [real] * 60 + [inc],
    })
    res_s = vu.apurar_validacao(a_s, b_s, adj_s, g_s, pop)
    assert res_s["portoes_de_decisao"]["sensivel_a_inconclusivos"] is True
    assert res_s["portoes_de_decisao"]["manter_regra"] is False
    assert res_s["portoes_de_decisao"]["manter_regra_estimador_principal"] is True

    # Cenário C: recalibrar (PECA com 10/60 = 16,7% > 15%) e estudar qtd > 1 acima mediana (13/60 = 21,7% > 20%).
    g_r, a_r, b_r, adj_r = _montar_gabarito_e_leituras({
        "peca": [u_p] * 50 + [esp] * 10,
        "lote": [u_l] * 60,
        "atipico_sem_aviso": [u_o] * 13 + [real] * 47,
        "controle": [real] * 60,
    })
    res_r = vu.apurar_validacao(a_r, b_r, adj_r, g_r, pop)
    assert res_r["portoes_de_decisao"]["recalibrar"] is True
    assert res_r["portoes_de_decisao"]["estudar_qtd_maior_1_acima_mediana"] is True
    assert res_r["portoes_de_decisao"]["manter_regra"] is False

    # Cenário D: pausar_metodo quando taxa de inconclusivos pós-adjudicação > 25% em QUALQUER estrato (ex.: controle 16/60).
    g_p, a_p, b_p, adj_p = _montar_gabarito_e_leituras({
        "peca": [u_p] * 60,
        "lote": [u_l] * 60,
        "atipico_sem_aviso": [real] * 60,
        "controle": [real] * 44 + [inc] * 16,  # 16/60 = 26,7% > 25%
    })
    res_p = vu.apurar_validacao(a_p, b_p, adj_p, g_p, pop)
    assert res_p["portoes_de_decisao"]["pausar_metodo"] is True
    assert res_p["portoes_de_decisao"]["manter_regra"] is False

    # Cenário E: pausar_metodo quando kappa binário principal < 0,70 (25 divergências em 150 pares -> kappa ~0,64).
    div_ab = (("unidade", "peca_em_embalagem"), ("especificação", None), ("unidade", "peca_em_embalagem"), {})
    g_k, a_k, b_k, adj_k = _montar_gabarito_e_leituras({
        "peca": [u_p] * 5 + [div_ab] * 25,
        "lote": [u_l] * 30,
        "atipico_sem_aviso": [real] * 30,
        "controle": [real] * 60,
    })
    res_k = vu.apurar_validacao(a_k, b_k, adj_k, g_k, pop)
    assert res_k["concordancia"]["binario_principal"]["kappa"] < 0.70
    assert res_k["portoes_de_decisao"]["pausar_metodo"] is True
    assert res_k["portoes_de_decisao"]["manter_regra"] is False

    # Cenário F: rigoroso no controle aceita k=1 em n=100 (4,66% <= 5%) no critério exato, mas não em Wilson.
    g_rig, a_rig, b_rig, adj_rig = _montar_gabarito_e_leituras({
        "peca": [u_p] * 95 + [esp] * 2,
        "lote": [u_l] * 95 + [esp] * 2,
        "atipico_sem_aviso": [real] * 71,
        "controle": [real] * 99 + [u_o],
    })
    pop_rig = {"peca": 500, "lote": 500, "atipico_sem_aviso": 250, "controle": 10000}
    res_rig_exato = vu.apurar_validacao(a_rig, b_rig, adj_rig, g_rig, pop_rig, criterio_controle="exato")
    res_rig_wilson = vu.apurar_validacao(a_rig, b_rig, adj_rig, g_rig, pop_rig, criterio_controle="wilson")
    assert res_rig_exato["por_estrato"]["controle"]["limite_superior_exato_95"] == pytest.approx(0.04656, abs=0.0001)
    assert res_rig_exato["portoes_de_decisao"]["manter_regra"] is True
    assert res_rig_wilson["portoes_de_decisao"]["manter_regra"] is False

    # Cenário G: recalibrar pelo limite inferior de Wilson > 10% mesmo quando ponto <= 15% (140/1000 = 14%).
    g_inf, a_inf, b_inf, adj_inf = _montar_gabarito_e_leituras({
        "peca": [u_p] * 860 + [esp] * 140,
        "lote": [u_l] * 60,
        "atipico_sem_aviso": [real] * 60,
        "controle": [real] * 60,
    })
    res_inf = vu.apurar_validacao(
        a_inf, b_inf, adj_inf, g_inf, {"peca": 2000, "lote": 200, "atipico_sem_aviso": 200, "controle": 5000}
    )
    assert res_inf["por_estrato"]["peca"]["proporcao"] == pytest.approx(0.14)
    assert res_inf["por_estrato"]["peca"]["ic_wilson_95"][0] > 0.10
    assert res_inf["portoes_de_decisao"]["recalibrar"] is True


def test_kappa_subtipos_com_pelo_menos_10_pares_e_quebra_estrato_3():
    u_p = (("unidade", "peca_em_embalagem"), ("unidade", "peca_em_embalagem"), None, {})
    u_l = (("unidade", "lote_qtd_1"), ("unidade", "lote_qtd_1"), None, {})
    u_div_sub = (("unidade", "peca_em_embalagem"), ("unidade", "outra_unidade"), ("unidade", "outra_unidade"), {})
    u_abaixo = (("unidade", "outra_unidade"), ("unidade", "outra_unidade"), None, {"acima_da_mediana": False, "quantidade_maior_que_1": True})
    u_acima_q1 = (("unidade", "outra_unidade"), ("unidade", "outra_unidade"), None, {"acima_da_mediana": True, "quantidade_maior_que_1": False})
    u_acima_q2 = (("unidade", "outra_unidade"), ("unidade", "outra_unidade"), None, {"acima_da_mediana": True, "quantidade_maior_que_1": True})
    real = (("preço real", None), ("preço real", None), None, {})

    g, a, b, adj = _montar_gabarito_e_leituras({
        "peca": [u_p] * 5 + [u_div_sub],
        "lote": [u_l] * 5,
        # Estrato 3 (n=10): 3 abaixo com qtd>1, 3 acima com qtd=1, 2 acima com qtd>1 (20% -> não dispara), 2 real.
        "atipico_sem_aviso": [u_abaixo] * 3 + [u_acima_q1] * 3 + [u_acima_q2] * 2 + [real] * 2,
        "controle": [real] * 10,
    })
    res = vu.apurar_validacao(a, b, adj, g, {"peca": 20, "lote": 20, "atipico_sem_aviso": 40, "controle": 100})
    sub = res["concordancia"]["subtipos_unidade"]
    # 19 pares onde ambos marcaram unidade (>= 10), distribuição não degenerada -> kappa calculado!
    assert sub["n"] == 19
    assert sub["kappa_aplicavel"] is True
    assert sub["kappa"] is not None and 0.85 < sub["kappa"] < 1.0

    q3 = res["por_estrato"]["atipico_sem_aviso"]["quebras"]
    assert q3["abaixo_da_mediana"]["unidade"] == 3
    assert q3["acima_da_mediana"]["unidade"] == 5
    assert q3["acima_da_mediana_com_qtd_maior_1"]["unidade"] == 2
    assert q3["acima_da_mediana_com_qtd_maior_1"]["proporcao_sobre_conclusivos_estrato"] == pytest.approx(0.20)
    assert res["portoes_de_decisao"]["estudar_qtd_maior_1_acima_mediana"] is False


@pytest.mark.parametrize("estrato_alto", vu.ESTRATOS)
def test_pausar_metodo_dispara_por_inconclusivos_acima_de_25_por_cento_em_qualquer_estrato(estrato_alto):
    u_p = (("unidade", "peca_em_embalagem"), ("unidade", "peca_em_embalagem"), None, {})
    u_l = (("unidade", "lote_qtd_1"), ("unidade", "lote_qtd_1"), None, {})
    real = (("preço real", None), ("preço real", None), None, {})
    inc = (("não deu para saber", None), ("não deu para saber", None), None, {})

    base = {
        "peca": [u_p] * 20,
        "lote": [u_l] * 20,
        "atipico_sem_aviso": [real] * 20,
        "controle": [real] * 20,
    }
    # 6 inconclusivos em 20 disponíveis = 30% > 25%.
    base[estrato_alto] = base[estrato_alto][:14] + [inc] * 6
    g, a, b, adj = _montar_gabarito_e_leituras(base)
    res = vu.apurar_validacao(a, b, adj, g, {"peca": 50, "lote": 50, "atipico_sem_aviso": 50, "controle": 200})
    assert res["portoes_de_decisao"]["pausar_metodo"] is True
    assert estrato_alto in res["portoes_de_decisao"]["motivos_pausa"]["estratos_acima_do_teto_de_inconclusivos"]
    assert res["portoes_de_decisao"]["manter_regra"] is False


def test_bordas_estrato_censo_unitario_amostra_unitaria_e_gabarito_vazio():
    u_p = (("unidade", "peca_em_embalagem"), ("unidade", "peca_em_embalagem"), None, {})
    u_l = (("unidade", "lote_qtd_1"), ("unidade", "lote_qtd_1"), None, {})
    esp = (("especificação", None), ("especificação", None), None, {})
    real = (("preço real", None), ("preço real", None), None, {})

    # Censo completo em marcados com theta == 0.0 -> metodo_ic == "censo_completo".
    g_c, a_c, b_c, adj_c = _montar_gabarito_e_leituras({
        "peca": [u_p] * 4,
        "lote": [u_l] * 4,
        "atipico_sem_aviso": [real] * 4,
        "controle": [real] * 4,
    })
    res_c = vu.apurar_validacao(a_c, b_c, adj_c, g_c, {"peca": 4, "lote": 4, "atipico_sem_aviso": 4, "controle": 4})
    marc_c = res_c["estimadores_estratificados"]["aviso_indevido_marcados"]
    assert marc_c["estimativa"] == 0.0
    assert marc_c["metodo_ic"] == "censo_completo"
    assert marc_c["ic_95"] == (0.0, 0.0)

    # Estrato não censitário com n_h == 1 e 0 < theta < 1 -> sem divisão por zero (n_h - 1 == 0).
    g_u, a_u, b_u, adj_u = _montar_gabarito_e_leituras({
        "peca": [u_p],
        "lote": [u_l] * 4 + [esp],
        "atipico_sem_aviso": [real] * 5,
        "controle": [real] * 5,
    })
    res_u = vu.apurar_validacao(a_u, b_u, adj_u, g_u, {"peca": 10, "lote": 20, "atipico_sem_aviso": 20, "controle": 50})
    marc_u = res_u["estimadores_estratificados"]["aviso_indevido_marcados"]
    assert marc_u["estimativa"] == pytest.approx((20 / 30) * 0.2)
    assert marc_u["variancia"] is None
    assert marc_u["metodo_ic"] == "indisponivel_n_menor_que_2"

    # Gabarito vazio não gera exceção nem divisão por zero e pausa o método.
    res_v = vu.apurar_validacao({}, {}, {}, {}, {"peca": 0, "lote": 0, "atipico_sem_aviso": 0, "controle": 0})
    assert res_v["portoes_de_decisao"]["pausar_metodo"] is True
    assert res_v["portoes_de_decisao"]["manter_regra"] is False
    assert res_v["estimadores_estratificados"]["prevalencia_unidade_carga"]["valido"] is False
