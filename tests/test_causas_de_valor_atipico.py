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


class MedicaoComStatus:
    """Responde por endereço com (status, corpo); o endereço que não está na lista responde 404."""

    def __init__(self, respostas: dict[str, tuple[int, bytes]]):
        self.respostas, self.pedidos = respostas, []

    def obter(self, base, parametros=None):
        self.pedidos.append(base)
        status, corpo = self.respostas.get(base, (404, b""))
        return Resposta(url=base, status=status, corpo=corpo, coletado_em="2026-11-25T00:00:00Z", do_cache=True)


@pytest.mark.parametrize("resposta", [(200, b""), (200, b'{"resultado": []}'), (200, b'{"resultado": null}'), (204, b""), (404, b""),
                                      (404, b'{"resultado": [{"idCompraItem": "x"}]}')])
def test_resposta_sem_itens_e_lista_vazia_e_segue_para_o_legado(resposta):
    m = MedicaoComStatus({causas.ITEM_POR_ID: resposta})
    assert causas.itens_da_resposta(m, causas.ITEM_POR_ID, {}) == []
    m.pedidos.clear()
    assert causas.registro_original(m, registro()) is None and m.pedidos == [causas.ITEM_POR_ID, causas.ITENS_DE_PREGAO_LEGADO]


@pytest.mark.parametrize("status", [0, 400, 429, 500, 503])
def test_falha_da_consulta_interrompe_e_nao_vira_item_ausente(status):
    for corpo in (b"", b'{"resultado": []}', b"<html>erro</html>"):
        m = MedicaoComStatus({causas.ITEM_POR_ID: (status, corpo)})
        with pytest.raises(RuntimeError, match=f"^Resposta {status} em {causas.ITEM_POR_ID}$"):
            causas.itens_da_resposta(m, causas.ITEM_POR_ID, {})
        m.pedidos.clear()
        with pytest.raises(RuntimeError, match=f"^Resposta {status} "):
            causas.registro_original(m, registro())
        assert m.pedidos == [causas.ITEM_POR_ID]  # não procura no legado o que a outra consulta deixou de responder
    with pytest.raises(RuntimeError, match=f"^Resposta {status} "):
        causas.registro_original(MedicaoComStatus({causas.ITENS_DE_PREGAO_LEGADO: (status, b"")}), registro())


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


CPF = "00011122233"
A, B, C, D = CPF[:3], CPF[3:6], CPF[6:9], CPF[9:]
FORMAS_DE_CPF = [f"{A} {B} {C} {D}", f"{A}.{B}.{C}/{D}", f"{A}.{B}.{C}\u2013{D}", f"{A}. {B}. {C} - {D}", f"{A}{B}{C}-{D}", f"{A}-{B}-{C}-{D}", CPF]


@pytest.mark.parametrize("documento", FORMAS_DE_CPF)
def test_trecho_e_marca_omitem_cpf_em_qualquer_escrita(documento):
    assert causas.trecho(f"Entrega para CPF {documento}, em mãos") == "Entrega para CPF [número omitido], em mãos"
    assert causas.marca_publica(f"FULANO {documento}") == causas.MARCA_OMITIDA


@pytest.mark.parametrize("documento", ["11.222.333/0001-81", "11222333000181", "11 222 333 0001 81", "11.222.333/0001\u201381", "11.222.333 / 0001 - 81",
                                       "11.222.333", "12.ABC.345/01DE-35", "12abc34501de35"])
def test_trecho_e_marca_omitem_cnpj_e_raiz(documento):
    assert causas.trecho(f"Fornecido por {documento} conforme edital") == "Fornecido por [número omitido] conforme edital"
    assert causas.marca_publica(f"MARCA {documento}") == causas.MARCA_OMITIDA


@pytest.mark.parametrize("texto", ["R$ 123.456.789,09", "R$ 12.345.678,90", "motor 220/380/440 60 HZ", "10/100/1000 MB/S", "SUPERMERCADO20",
                                   "7X02CT01WW, Serial Number:J5000C", "cx c/100", "180,170", "NEOCATE LCP 400GR", "GP INOX / GP INOX", "."])
def test_outros_numeros_continuam_no_trecho(texto):
    assert causas.trecho(texto) == texto


@pytest.mark.parametrize("marca", ["12.345.678 FULANO DE TAL", "12345678 FULANO DE TAL", "11.222.333/0001-81 FULANO DE TAL", "FULANO DE TAL " + CPF,
                                   f"FULANO DE TAL {A}{B}{C} {D}", "12.ABC.345 FULANO DE TAL",
                                   "FULANO DE TAL " + "x " * 110 + CPF])
def test_marca_com_sinal_de_uma_pessoa_sai_sem_o_nome(marca):
    tabela = causas.linha_da_tabela(linha(50.0, {1.5: True, 3.0: False}) | {"registro": registro(marca=marca)}, None, ["1,5"])
    assert tabela["marca"] == causas.MARCA_OMITIDA


@pytest.mark.parametrize("marca", ["LENOVO", "cx c/100", "180,170", "4", "NEOCATE LCP 400GR", "GP INOX / GP INOX", "", None])
def test_marca_comum_continua(marca):
    assert causas.marca_publica(marca) == (marca or "")


def rodar_medicao(monkeypatch, pasta, lidas=None, **campos) -> dict:
    """Roda a medição com um registro só, sem rede, e devolve o que iria para o JSON. O CSV cai em `pasta`."""
    gravado = {}
    monkeypatch.setattr(causas, "Medicao", object)
    monkeypatch.setattr(causas, "PASTA_RESULTADOS", pasta)
    monkeypatch.setattr(causas, "populacao", lambda m: [linha(50.0, {1.5: True, 3.0: True}) | {"registro": registro(**campos)}])
    monkeypatch.setattr(causas, "registro_original", lambda m, registro: None)
    monkeypatch.setattr(causas, "CAUSAS", {ITEM: (causas.UNIDADE, "Evidência de exemplo.")} if lidas is None else lidas)
    monkeypatch.setattr(causas, "gravar", lambda nome, doc, m, conteudo: gravado.update(conteudo))
    causas.main()
    return gravado


def test_medicao_grava_sem_o_nome_que_veio_na_marca(monkeypatch, tmp_path):
    gravado = rodar_medicao(monkeypatch, tmp_path, marca="12.345.678 FULANO DE TAL", objetoCompra=f"Entrega ao CPF {FORMAS_DE_CPF[0]}")
    csv = (tmp_path / "m13_causas_de_valor_atipico.csv").read_bytes().decode("utf-8-sig")
    assert gravado["tabela"][0]["marca"] == causas.MARCA_OMITIDA and "Evidência de exemplo." in csv and "\r" not in csv
    for saida in (csv, json.dumps(gravado, ensure_ascii=False)):
        assert "FULAN" not in saida and FORMAS_DE_CPF[0] not in saida


@pytest.mark.parametrize("campos", [
    {"objetoCompra": "Contratação de Fulana de Tal para o evento"},     # a razão social do fornecedor
    {"nomeUasg": "FUNDO 11222333 DE EXEMPLO"},                          # a raiz do CNPJ dele
    {"estado": f"MG {FORMAS_DE_CPF[1]}"}, {"esfera": FORMAS_DE_CPF[0]}])  # campos que saem como vieram
@pytest.mark.parametrize("lidas", [None, {}], ids=["gravação", "terminal"])
def test_conferencia_final_impede_a_saida_de_cpf_e_de_nome(monkeypatch, tmp_path, capsys, campos, lidas):
    """Sem causa lida, a tabela iria para o terminal: a conferência vem antes das duas saídas."""
    monkeypatch.setattr(causas, "gravar", None)
    with pytest.raises(causas.m16.MedicaoInterrompida) as erro:
        rodar_medicao(monkeypatch, tmp_path, lidas, **campos)
    saida = capsys.readouterr()
    assert list(tmp_path.iterdir()) == [] and saida.out == saida.err == ""
    assert not any(texto in str(erro.value).upper() for texto in ("FULANA", "11222333", *FORMAS_DE_CPF))


def test_conferencia_final_tambem_ve_a_evidencia_e_a_marca(monkeypatch, tmp_path):
    with pytest.raises(causas.m16.MedicaoInterrompida, match="nada foi gravado"):
        rodar_medicao(monkeypatch, tmp_path, {ITEM: (causas.UNIDADE, f"Pedido de {FORMAS_DE_CPF[0]}")})
    monkeypatch.setattr(causas, "marca_publica", causas.trecho)
    with pytest.raises(causas.m16.MedicaoInterrompida, match="nada foi gravado"):
        rodar_medicao(monkeypatch, tmp_path, marca="12345678 BELTRANO")
    assert list(tmp_path.iterdir()) == []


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
