"""Preço de serviço: contrato do registro, unidades, regra de comparação e série gravada. Sem rede; tudo aqui é inventado."""
import copy
import json
import socket
import traceback
from pathlib import Path

import pytest

from investigacao.comum import PASTA_DADOS, PASTA_RESULTADOS
from investigacao.texto import normalizar_unidade
from observatorio import precos, servicos as s
from tests.ficticio import CPF, NOMES_SECRETOS, PALAVRAS_SECRETAS

UASG = "012345"
COMPRA = UASG + "05000012026"
UNITARIO = s.PRECO_UNITARIO


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


def registro(chave=1, **campos) -> dict:
    """Um registro como a consulta devolve, com fornecedor e textos que não podem sair de `normalizar`."""
    return {
        "idCompra": COMPRA, "idItemCompra": chave, "forma": "SISPP", "modalidade": 5, "criterioJulgamento": "1", "numeroItemCompra": 1,
        "descricaoItem": "SERVICO DE EXEMPLO", "codigoItemCatalogo": 100, "nomeUnidadeMedida": "METRO QUADRADO", "siglaUnidadeMedida": "M2",
        "quantidade": 50.0, "precoUnitario": 10.0, "percentualMaiorDesconto": 0.0, "niFornecedor": CPF, "nomeFornecedor": NOMES_SECRETOS["pf"],
        "codigoUasg": UASG, "nomeUasg": "UNIDADE DE EXEMPLO", "codigoMunicipio": 1, "municipio": "Exemplo", "estado": "SP", "codigoOrgao": 1,
        "nomeOrgao": "ORGAO DE EXEMPLO", "poder": "E", "esfera": "F", "dataCompra": "2026-03-10",
        "dataHoraAtualizacaoCompra": "2026-03-11T10:00:00.1", "dataHoraAtualizacaoItem": "2026-03-11T10:00:00.1", "dataResultado": "2026-03-10",
        "dataHoraAtualizacaoUasg": "2026-03-11T10:00:00.1", "objetoCompra": f"Contratação de {NOMES_SECRETOS['mei']}",
        "descricaoDetalhadaItem": f"Executor {NOMES_SECRETOS['pe']}, {CPF}", "dataAtualizacaoFato": "2026-03-11T10:00:00.1", **campos}


def preco(chave=1, valor=10.0, compra=1, **campos) -> s.PrecoDeServico:
    padrao = {"codigo": 100, "data": "2026-03-10", "quantidade": 50.0, "unidade": "METRO QUADRADO", "criterio": UNITARIO, "uf": "SP", "uasg": UASG,
              "esfera": "F"}
    return s.PrecoDeServico(registro=chave, compra=f"{UASG}{compra:011d}", preco=valor, **{**padrao, **campos})


def consulta(codigo=100, lidos=1, na_fonte=None, **campos) -> dict:
    endereco = "https://dadosabertos.compras.gov.br/modulo-pesquisa-preco/3_consultarServico"
    return {"codigo": codigo, "url": f"{endereco}?codigoItemCatalogo={codigo}&pagina=1", "coletado_em": "2026-12-25T12:00:00Z", "sha256": "a" * 64,
            "registros_na_fonte": lidos if na_fonte is None else na_fonte, "registros_lidos": lidos, **campos}


def sem_vazamento(texto: str) -> bool:
    return CPF not in texto and not any(palavra in texto.upper() for palavra in PALAVRAS_SECRETAS)


# ---------- contrato ----------

def test_registro_da_fonte_vira_so_o_que_serve_a_comparacao():
    assert s.normalizar(registro(7)) == s.PrecoDeServico(7, COMPRA, 100, "2026-03-10", 10.0, 50.0, "METRO QUADRADO", UNITARIO, "SP", UASG, "F")


def test_nada_do_fornecedor_nem_texto_livre_sai():
    fonte = registro()
    assert not sem_vazamento(json.dumps(fonte, ensure_ascii=False))
    assert sem_vazamento(repr(s.normalizar(fonte)))
    assert not {"niFornecedor", "nomeFornecedor", "objetoCompra", "descricaoDetalhadaItem"} & set(s.PrecoDeServico._fields)


def test_numero_da_compra_recupera_o_zero_da_frente():
    assert s.normalizar(registro(idCompra=COMPRA[1:])).compra == COMPRA


@pytest.mark.parametrize("campo", sorted(s.CAMPOS))
def test_campo_que_falta_para_a_leitura(campo):
    fonte = registro()
    del fonte[campo]
    with pytest.raises(s.ServicoInvalido, match="idItemCompra" if campo == "idItemCompra" else rf"^Registro 1: falta {campo}$"):
        s.normalizar(fonte)


def test_campo_novo_e_ignorado():
    assert s.normalizar(registro(campoNovo="x")) == s.normalizar(registro())


@pytest.mark.parametrize("campo, valor", [
    ("idCompra", int(COMPRA)), ("idCompra", "999999" + COMPRA[6:]), ("idCompra", COMPRA[2:]), ("idCompra", COMPRA + "0"), ("idCompra", None),
    ("codigoItemCatalogo", "100"), ("codigoItemCatalogo", True), ("codigoItemCatalogo", -1), ("codigoItemCatalogo", None),
    ("codigoUasg", 12345), ("codigoUasg", "12345"), ("codigoUasg", "٠١٢٣٤٥"),
    ("dataCompra", "2026-02-30"), ("dataCompra", "10/03/2026"), ("dataCompra", "20260310"), ("dataCompra", None), ("dataCompra", "2026-03-10\n"),
    ("precoUnitario", None), ("precoUnitario", "10.0"), ("precoUnitario", -0.01), ("precoUnitario", float("nan")), ("precoUnitario", float("inf")),
    ("precoUnitario", True), ("quantidade", None), ("quantidade", -1), ("percentualMaiorDesconto", None), ("percentualMaiorDesconto", "0"),
    ("estado", "sp"), ("estado", None), ("estado", "ZZ"), ("estado", "XX"), ("estado", ["SP"]),
    ("esfera", 1), ("nomeUnidadeMedida", 3), ("nomeUnidadeMedida", "UNIDADE INVENTADA"),
    ("criterioJulgamento", "7"), ("criterioJulgamento", 1), ("criterioJulgamento", None)])
def test_valor_fora_do_contrato_para_a_leitura(campo, valor):
    with pytest.raises(s.ServicoInvalido, match=rf"^Registro 1: {campo} fora do contrato$"):
        s.normalizar(registro(**{campo: valor}))


def test_aceita_as_27_ufs_e_o_exterior():
    lugares = "AC AL AM AP BA CE DF ES EX GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO".split()
    assert [s.normalizar(registro(estado=uf)).uf for uf in lugares] == lugares
    lidos = [preco(chave, uf=uf) for chave, uf in enumerate(lugares)]
    assert [linha.uf for linha in s.montar(lidos, [consulta(lidos=28)]).precos] == lugares
    assert s.UFS == precos._LUGARES == set(lugares)  # a mesma lista dos materiais


@pytest.mark.parametrize("fonte", [None, [], "x", {}, {"idItemCompra": "1"}, {"idItemCompra": True}, {"idItemCompra": -1}])
def test_sem_chave_inteira_nao_ha_registro(fonte):
    with pytest.raises(s.ServicoInvalido, match="sem idItemCompra inteiro"):
        s.normalizar(fonte)


def test_a_mensagem_de_erro_nao_traz_o_conteudo():
    for campos in ({"criterioJulgamento": NOMES_SECRETOS["pf"]}, {"nomeUnidadeMedida": NOMES_SECRETOS["pf"]}, {"dataCompra": CPF}):
        with pytest.raises(s.ServicoInvalido) as erro:
            s.normalizar(registro(**campos))
        assert sem_vazamento("".join(traceback.format_exception(erro.value)))


@pytest.mark.parametrize("codigo, percentual, esperado", [
    ("V", 0.0, UNITARIO), ("1", 0.0, UNITARIO), (" 1 ", 0.0, UNITARIO), ("1", 5.0, s.MAIOR_DESCONTO), ("D", 0.0, s.MAIOR_DESCONTO),
    ("2", 0.0, s.MAIOR_DESCONTO), ("0", 0.0, s.NAO_CONFIRMADO), (" ", 5.0, s.NAO_CONFIRMADO), ("4", 0.0, "técnica e preço"),
    (" 4", 0.0, "técnica e preço")])
def test_criterio_segue_a_regra_dos_materiais_mais_tecnica_e_preco(codigo, percentual, esperado):
    assert s.normalizar(registro(criterioJulgamento=codigo, percentualMaiorDesconto=percentual)).criterio == esperado


# ---------- unidades ----------

@pytest.mark.parametrize("na_fonte, esperada", [("METRO CÚBICO", "METRO CUBICO"), (" Kilograma ", "KILOGRAMA"), ("MÊS / MESES", "MES / MESES"),
                                                ("DIÁRIA FRANQUIA HAB.", "DIARIA FRANQUIA HAB"), (None, None), ("", None), ("  ", None)])
def test_unidade_na_forma_da_tabela(na_fonte, esperada):
    assert s.normalizar(registro(nomeUnidadeMedida=na_fonte)).unidade == esperada


def test_a_tabela_de_unidades_esta_na_forma_normalizada_e_separa_o_que_mede():
    assert all(normalizar_unidade(unidade) == unidade and type(mede) is bool for unidade, mede in s.UNIDADES.items())
    assert len(s.UNIDADES) == 53
    assert all(s.UNIDADES[unidade] for unidade in ("METRO QUADRADO", "KILOGRAMA", "HORA", "DIA", "KILOMETRO RODADO"))
    assert not any(s.UNIDADES[unidade] for unidade in ("UNIDADE", "OUTRAS UNIDADES", "POSTO", "MES / MESES", "FIXO MENSAL", "UND SERVICO TECNICO"))


# ---------- quem entra na comparação ----------

@pytest.mark.parametrize("campos, motivo", [
    ({}, None), ({"quantidade": 1.01}, None), ({"quantidade": 1.0}, s.QUANTIDADE_UM), ({"quantidade": 0.5}, s.QUANTIDADE_UM),
    ({"quantidade": 0.0}, s.QUANTIDADE_UM), ({"unidade": "UNIDADE"}, s.UNIDADE_QUE_NAO_MEDE), ({"unidade": None}, s.SEM_UNIDADE),
    ({"valor": 0.0}, s.SEM_PRECO), ({"criterio": s.MAIOR_DESCONTO}, s.MAIOR_DESCONTO), ({"criterio": s.NAO_CONFIRMADO}, s.NAO_CONFIRMADO),
    ({"criterio": "técnica e preço"}, "técnica e preço")])
def test_motivo_de_fora(campos, motivo):
    assert s.motivo_de_fora(preco(**campos)) == motivo


def test_vale_o_primeiro_motivo_da_ordem():
    assert s.MOTIVOS == (s.MAIOR_DESCONTO, s.NAO_CONFIRMADO, "técnica e preço", s.SEM_PRECO, s.SEM_UNIDADE, s.UNIDADE_QUE_NAO_MEDE, s.QUANTIDADE_UM)
    assert s.motivo_de_fora(preco(valor=0.0, unidade=None, quantidade=1.0, criterio=s.MAIOR_DESCONTO)) == s.MAIOR_DESCONTO
    assert s.motivo_de_fora(preco(valor=0.0, unidade=None, quantidade=1.0)) == s.SEM_PRECO
    assert s.motivo_de_fora(preco(unidade=None, quantidade=1.0)) == s.SEM_UNIDADE
    assert s.motivo_de_fora(preco(unidade="UNIDADE", quantidade=1.0)) == s.UNIDADE_QUE_NAO_MEDE


# ---------- grupos ----------

def test_variacao_entre_precos_e_entre_compras():
    # A compra A repete o mesmo preço cinco vezes: entre os preços ela pesa cinco, e entre as compras, um.
    variacao = s.medir_variacao([("A", 10.0)] * 5 + [("B", 20.0), ("C", 40.0), ("C", 80.0)])
    assert variacao == s.Variacao(8, 3, 10.0, 2.5, 40 / 15)


def test_itens_repetidos_de_uma_compra_nao_fazem_o_grupo_parecer_regular():
    pares = [("A", 10.0)] * 60 + [(f"C{numero}", 4.0 ** numero) for numero in range(10)]
    variacao = s.medir_variacao(pares)
    assert variacao.entre_precos == 1.0 and variacao.entre_compras > s.VARIACAO_MAXIMA_ENTRE_COMPRAS
    assert s.motivo_do_grupo(variacao) == s.VARIA_ENTRE_COMPRAS


@pytest.mark.parametrize("precos, compras, entre_precos, entre_compras, motivo", [
    (20, 10, 3.12, 2.46, None), (19, 10, 1.0, 1.0, s.POUCOS_PRECOS), (20, 9, 1.0, 1.0, s.POUCAS_COMPRAS), (19, 9, 9.0, 9.0, s.POUCOS_PRECOS),
    (20, 10, 3.121, 1.0, s.VARIA_ENTRE_PRECOS), (20, 10, 1.0, 2.461, s.VARIA_ENTRE_COMPRAS), (20, 10, 9.0, 9.0, s.VARIA_ENTRE_PRECOS)])
def test_limites_do_grupo(precos, compras, entre_precos, entre_compras, motivo):
    assert s.motivo_do_grupo(s.Variacao(precos, compras, 1.0, entre_precos, entre_compras)) == motivo


def test_avaliar_junta_por_codigo_e_unidade_e_so_o_que_entra():
    regular = [preco(chave, 10.0 + chave % 3, chave % 12) for chave in range(1, 25)]
    fora = [preco(100 + n, 9_999.0, 50 + n, quantidade=1.0) for n in range(5)] + [preco(200 + n, 1.0, n, unidade="UNIDADE") for n in range(30)]
    outros = [preco(300, 5.0, unidade="HORA"), preco(301, 5.0, codigo=99)]
    grupos = s.avaliar([*fora, *regular, *outros])
    assert [(grupo.codigo, grupo.unidade, grupo.variacao.precos, grupo.motivo) for grupo in grupos] == [
        (99, "METRO QUADRADO", 1, s.POUCOS_PRECOS), (100, "HORA", 1, s.POUCOS_PRECOS), (100, "METRO QUADRADO", 24, None)]
    assert grupos[2].variacao.compras == 12 and grupos[2].variacao.mediana == 11.0
    assert s.avaliar(fora) == []


# ---------- série gravada ----------

def serie() -> s.SerieDeServicos:
    return s.montar([preco(2, 5.0), preco(1), preco(3, codigo=99, unidade=None, esfera=None)], [consulta(100, 2, 900), consulta(99, 1)])


def test_serie_vai_e_volta_igual(tmp_path):
    destino = tmp_path / "nova" / "servicos.json"
    s.salvar(serie(), destino)
    lida = s.carregar(destino)
    assert lida == serie() and [linha.registro for linha in lida.precos] == [3, 1, 2]
    assert b"\r" not in destino.read_bytes() and [arquivo.name for arquivo in destino.parent.iterdir()] == ["servicos.json"]


@pytest.mark.parametrize("destino", [PASTA_RESULTADOS / "servicos.json", PASTA_DADOS / ".." / "servicos.json"])
def test_serie_nao_vai_para_pasta_versionada(destino):
    with pytest.raises(ValueError, match="dados/"):
        s.salvar(serie(), destino)
    assert not destino.exists()


def test_falha_na_gravacao_da_serie_preserva_o_arquivo_e_nao_deixa_sobra(tmp_path, monkeypatch):
    destino = tmp_path / "servicos.json"
    destino.write_text("antigo", encoding="utf-8")

    def falhar(*_):
        raise PermissionError("arquivo em uso")
    monkeypatch.setattr(Path, "replace", falhar)
    with pytest.raises(PermissionError, match="em uso"):
        s.salvar(serie(), destino)
    assert [arquivo.name for arquivo in tmp_path.iterdir()] == ["servicos.json"] and destino.read_text(encoding="utf-8") == "antigo"


def test_serie_so_vai_para_json(tmp_path):
    with pytest.raises(ValueError, match="json"):
        s.salvar(serie(), tmp_path / "servicos.csv")


@pytest.mark.parametrize("precos, consultas, motivo", [
    ([preco()], [], "de onde veio"),
    ([preco()], [consulta(url="http://dadosabertos.compras.gov.br/modulo-pesquisa-preco/3_consultarServico?codigoItemCatalogo=1")], "de onde veio"),
    ([preco()], [consulta(url="https://exemplo.com/modulo-pesquisa-preco/3_consultarServico?codigoItemCatalogo=1")], "de onde veio"),
    ([preco()], [consulta(sha256="A" * 64)], "de onde veio"), ([preco()], [consulta(coletado_em="2026-12-25")], "de onde veio"),
    ([preco()], [consulta(na_fonte=0)], "de onde veio"), ([preco()], [consulta(extra=1)], "de onde veio"), ([preco()], [None], "de onde veio"),
    ([preco(1), preco(1)], [consulta(lidos=2)], "repetido"), ([preco()], [consulta(99)], "nenhuma consulta pediu"),
    ([preco()], [consulta(lidos=2)], "quantidade de registros"), ([preco()], [consulta(), consulta()], "quantidade de registros"),
    ([preco(quantidade="50")], [consulta()], "fora do contrato"), ([preco(uf="sp")], [consulta()], "fora do contrato"),
    ([preco(uf="ZZ")], [consulta()], "fora do contrato"), ([preco(uf=["SP"])], [consulta()], "fora do contrato"),
    ([preco(uasg="999999")], [consulta()], "fora do contrato"), ([preco(criterio="x")], [consulta()], "fora do contrato"),
    ([preco(unidade="x")], [consulta()], "fora do contrato"), ([preco(unidade=["UNIDADE"])], [consulta()], "fora do contrato"),
    ([preco(data="2026-13-01")], [consulta()], "fora do contrato"), ([preco(valor=float("nan"))], [consulta()], "fora do contrato")])
def test_serie_incoerente_e_recusada(precos, consultas, motivo):
    with pytest.raises(s.ServicoInvalido, match=motivo):
        s.montar(precos, consultas)


def _alterar(conteudo: dict, caminho: list, valor) -> dict:
    novo = copy.deepcopy(conteudo)
    alvo = novo
    for passo in caminho[:-1]:
        alvo = alvo[passo]
    alvo[caminho[-1]] = valor
    return novo


@pytest.mark.parametrize("caminho, valor", [
    (["precos", 0, "preco"], 99.0), (["precos", 0, "unidade"], "HORA"), (["precos", 0, "codigo"], 100), (["precos", 0, "fornecedor"], "x"),
    (["consultas", 0, "registros_na_fonte"], 5), (["consultas", 0, "registros_lidos"], True), (["sha256_conteudo"], "0" * 64),
    (["versao_formato"], 2), (["versao_formato"], True), (["fonte"], "outra"), (["extra"], 1), (["precos"], {}), (["consultas"], {}),
    (["precos", 0], None)])
def test_arquivo_mexido_e_recusado(tmp_path, caminho, valor):
    destino = tmp_path / "servicos.json"
    destino.write_text(json.dumps(_alterar(serie().conteudo, caminho, valor)), encoding="utf-8")
    with pytest.raises(s.ServicoInvalido):
        s.carregar(destino)


@pytest.mark.parametrize("uf", ["ZZ", "XX"])
def test_arquivo_com_uf_que_nao_existe_e_recusado_mesmo_com_o_resumo_certo(tmp_path, uf):
    destino = tmp_path / "servicos.json"
    destino.write_text(json.dumps(s.SerieDeServicos((preco(uf=uf),), (consulta(),)).conteudo), encoding="utf-8")
    with pytest.raises(s.ServicoInvalido, match="registro fora do contrato"):
        s.carregar(destino)


@pytest.mark.parametrize("texto", ["", "{", "[]", "null", '{"versao_formato": 1, "versao_formato": 1}'])
def test_arquivo_que_nao_e_a_serie_e_recusado(tmp_path, texto):
    destino = tmp_path / "servicos.json"
    destino.write_text(texto, encoding="utf-8")
    with pytest.raises(s.ServicoInvalido):
        s.carregar(destino)
    with pytest.raises(s.ServicoInvalido, match="não pôde ser lido"):
        s.carregar(tmp_path / "outro.json")
