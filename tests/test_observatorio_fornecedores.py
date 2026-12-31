"""Mascaramento, contagem de fornecedores distintos e lista de quem fornece. Fornecedores fictícios, sem rede."""
import itertools
import random
import re

import pytest

from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from investigacao.documento import normalizar_documento
from observatorio import fornecedores as f
from observatorio import precos
from tests import ficticio
from tests.ficticio import registro

CLASSE_POR_REGISTRO = {
    1: p.PESSOA_JURIDICA, 31: p.PESSOA_JURIDICA, 49: p.PESSOA_JURIDICA,
    35: p.PESSOA_FISICA, 48: p.PESSOA_FISICA,            # CPF; nome sem documento
    37: p.MEI, 38: p.UMA_PESSOA, 39: p.MEI, 40: p.MEI,   # a matriz acompanha a filial
    41: p.SEM_CONFIRMACAO, 42: p.ESTRANGEIRO, 43: p.ESTRANGEIRO, 44: p.ESTRANGEIRO, 45: p.NAO_RECONHECIDO,
    46: p.NAO_IDENTIFICADO, 47: p.NAO_IDENTIFICADO}


def tratar(registros: list[dict], cadastro=None):
    """As linhas, com o fornecedor aplicado, por chave; e o resultado da identificação."""
    juncao = precos.juntar([registros])["registros"]
    linhas = precos.tratar(juncao)
    fornecedores = f.aplicar(linhas, juncao, cadastro if cadastro is not None else ficticio.cadastro())
    return {linha["registro"]: linha for linha in linhas}, fornecedores


# ---------- classes ----------

def test_classe_de_cada_tipo_de_fornecedor():
    linhas, _ = tratar(ficticio.registros())
    assert {chave: linhas[chave]["fornecedor_classe"] for chave in CLASSE_POR_REGISTRO} == CLASSE_POR_REGISTRO


def test_so_pessoa_juridica_confirmada_tem_nome_e_documento():
    linhas, fornecedores = tratar(ficticio.registros())
    for linha in linhas.values():
        exibido = linha["fornecedor_classe"] == p.PESSOA_JURIDICA
        assert (linha["fornecedor_nome"] is not None) is exibido and (linha["fornecedor_documento"] is not None) is exibido
    exibidos = {publico["documento"] for publico in fornecedores.publicos if publico["documento"]}
    assert exibidos == {ficticio.DISTRIBUIDORA, ficticio.INDUSTRIA, ficticio.HOSTIL}


def test_sem_cruzamento_ninguem_tem_nome():
    linhas, fornecedores = tratar(ficticio.registros(), f.SEM_CADASTRO)
    assert all(linha["fornecedor_nome"] is None and linha["fornecedor_documento"] is None for linha in linhas.values())
    assert linhas[1]["fornecedor_classe"] == p.SEM_CONFIRMACAO  # "LTDA" na razão social não basta
    assert all(publico["nome"] is None for publico in fornecedores.publicos)


def test_nome_do_cadastro_quando_a_compra_traz_mais_de_um():
    linhas, _ = tratar(ficticio.registros())
    assert {linhas[chave]["fornecedor_nome"] for chave in (31, 32, 33, 34)} == {"INDUSTRIA EXEMPLO S.A."}


def test_nome_da_compra_mais_recente_com_ressalva_quando_o_cadastro_nao_traz():
    registros = [registro(1, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="EXEMPLO ANTIGA SA", dataCompra="2024-01-01"),
                 registro(2, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="EXEMPLO NOVA SA", dataCompra="2026-01-01")]
    linhas, fornecedores = tratar(registros, f.CadastroDoMes(natureza=ficticio.NATUREZA))
    assert linhas[1]["fornecedor_nome"] == linhas[2]["fornecedor_nome"] == "EXEMPLO NOVA SA"
    assert fornecedores.publicos[0]["ressalva"] == p.RESSALVA_SEM_NOME_NO_CADASTRO
    lista = f.quem_fornece(list(linhas.values()), fornecedores)
    assert lista["com_nome"][0]["ressalva"] == p.RESSALVA_SEM_NOME_NO_CADASTRO


def test_razao_social_do_cadastro_com_sinal_de_uma_pessoa_mascara():
    cadastro = f.CadastroDoMes(natureza=ficticio.NATUREZA, socios=ficticio.SOCIOS,
                               ler_razoes_sociais=lambda basicos: ficticio.razoes({"33444555": "33.444.555 FULANA SECRETA DE EXEMPLO"}))
    linhas, _ = tratar([registro(1)], cadastro)
    assert linhas[1]["fornecedor_classe"] == p.MEI and linhas[1]["fornecedor_nome"] is None


def test_razao_social_so_e_lida_para_quem_a_regra_exibe():
    cadastro = ficticio.Cadastro()
    tratar(ficticio.registros(), cadastro.do_mes())
    # A matriz passa pela regra antes de a filial a mascarar; os demais mascarados nem são pedidos.
    assert cadastro.pedidos == [frozenset({"22333444", "33444555", "77888999", "88999000"})]


def test_socio_chega_so_como_numero_e_tipo():
    assert all(isinstance(quantos, int) and tipo in p.TIPOS_DE_QUADRO for quantos, tipo in ficticio.SOCIOS.values())
    com_nome = {**ficticio.SOCIOS, "33444555": [2, ficticio.NOMES_SECRETOS["socio"]]}
    with pytest.raises(m15.MedicaoInterrompida) as erro:  # um nome no lugar do tipo para o tratamento
        tratar([registro(1)], f.CadastroDoMes(natureza=ficticio.NATUREZA, socios=com_nome))
    assert ficticio.NOMES_SECRETOS["socio"] not in str(erro.value)


@pytest.mark.parametrize("campos,classe", [
    ({"tipoPessoa": "PE"}, p.ESTRANGEIRO),
    ({"tipoPessoa": "PF"}, p.PESSOA_FISICA),
    ({"tipoPessoa": "PJ"}, p.PESSOA_JURIDICA),
    ({"naturezaJuridicaId": "2135"}, p.MEI),
    ({"naturezaJuridicaId": "2305"}, p.UMA_PESSOA),
    ({"niFornecedor": "***.456.789-**"}, p.PESSOA_FISICA),
    ({"niFornecedor": "estrangeiro"}, p.ESTRANGEIRO),
    ({"niFornecedor": ficticio.PASSAPORTE}, p.NAO_RECONHECIDO),
    ({"niFornecedor": ficticio.PASSAPORTE, "tipoPessoa": "PE"}, p.ESTRANGEIRO),
    ({"niFornecedor": ficticio.DISTRIBUIDORA[:-1] + str((int(ficticio.DISTRIBUIDORA[-1]) + 1) % 10)}, p.NAO_RECONHECIDO),
    ({"nomeFornecedor": f"FULANA DE EXEMPLO {ficticio.CPF}"}, p.MEI),
    ({"nomeFornecedor": None}, p.SEM_CONFIRMACAO),
])
def test_sinais_da_propria_compra(campos, classe):
    linhas, _ = tratar([registro(1, **campos)])
    assert linhas[1]["fornecedor_classe"] == classe


@pytest.mark.parametrize("nome", [
    "FULANO DE TAL 123456789-09 ME", "FULANO DE TAL 123.456.789/09", "FULANO DE TAL 123.456.789 - 09", "FULANO DE TAL 123.456.789–09",
    "FULANO DE TAL 123. 456. 789-09", "FULANO DE TAL 12345678909 ME", "12345678909 FULANO DE TAL", "11.222.333/0001-81 FULANO DE TAL",
    f"{ficticio.cnpj('12ABC3450001')} FULANO DE TAL"])
def test_documento_na_razao_social_mascara_e_o_nome_sozinho_fica_em_segredo(nome):
    linhas, fornecedores = tratar([registro(1, nomeFornecedor=nome), registro(2, niFornecedor=ficticio.INDUSTRIA, marca="Fulano de Tal",
                                                                             nomeFornecedor="INDUSTRIA EXEMPLO S.A.")])
    assert (linhas[1]["fornecedor_classe"], linhas[1]["fornecedor_nome"], linhas[1]["fornecedor_documento"]) == (p.MEI, None, None)
    assert linhas[2]["marca"] is None and linhas[2]["marca_omitida"] is True  # o nome sem o documento, na compra de outro
    assert fornecedores.guarda.achado("venda de Fulano de Tal") == "nome"


def test_um_registro_com_sinal_mascara_o_fornecedor_inteiro():
    linhas, _ = tratar([registro(1), registro(2, nomeFornecedor="33.444.555 FULANA SECRETA DE EXEMPLO")])
    assert linhas[1]["fornecedor_classe"] == linhas[2]["fornecedor_classe"] == p.MEI


def test_filial_e_mascarada_junto_com_a_matriz():
    matriz = registro(1, niFornecedor=ficticio.MATRIZ, nomeFornecedor=ficticio.NOMES_SECRETOS["matriz"])
    filial = registro(2, niFornecedor=ficticio.FILIAL, nomeFornecedor=f"88.999.000 {ficticio.NOMES_SECRETOS['filial']}")
    assert tratar([matriz])[0][1]["fornecedor_classe"] == p.PESSOA_JURIDICA  # sozinha, a regra a exibe
    linhas, fornecedores = tratar([matriz, filial])
    assert linhas[1]["fornecedor_classe"] == linhas[2]["fornecedor_classe"] == p.MEI
    assert len(fornecedores.publicos) == 2  # continuam dois fornecedores


# ---------- marca ----------

@pytest.mark.parametrize("marca,omitida", [
    ("MARCA EXEMPLO", False), (None, False), ("MODELO 2000", False),
    ("Reservada", True),                       # palavra da razão social do próprio fornecedor
    ("cicrana azul", True),
    ("MATERIAIS LTDA", False),                 # palavras que servem a qualquer empresa
    (f"cnpj {ficticio.SLU}", True),
    ("11.222.333/0001-" + ficticio.SLU[-2:], True),
    (ficticio.CPF, True),
    ("beltrano oculto, de exemplo", True),     # nome inteiro de outro fornecedor mascarado
])
def test_marca_que_identifica_um_mascarado_e_omitida(marca, omitida):
    registros = [registro(1, niFornecedor=ficticio.SLU, nomeFornecedor=ficticio.NOMES_SECRETOS["slu"], marca=marca),
                 registro(2, niFornecedor=ficticio.MEI, nomeFornecedor=f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}"),
                 registro(3, niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["mei"])]
    linhas, _ = tratar(registros)
    assert linhas[1]["marca_omitida"] is omitida
    assert linhas[1]["marca"] == (None if omitida else marca)


def test_marca_igual_ao_nome_de_empresa_exibida_continua():
    linhas, _ = tratar([registro(1, marca="MODELO")])
    assert linhas[1]["marca"] == "MODELO" and linhas[1]["marca_omitida"] is False


CPF_DA_FONTE = "***.456.789-**"                  # a fonte já entrega assim
COM_LETRAS = ficticio.cnpj("12ABC3450001")       # limitada de um sócio só
FILIAL_COM_LETRAS = ficticio.cnpj("12ABC3450002")
EXIBIDA_COM_LETRAS = ficticio.cnpj("98XYZ7650001")
RAIZ_DE_PALAVRA = ficticio.cnpj("COMERCIO0001")  # a raiz de um CNPJ com letras pode ser uma palavra
CADASTRO_COM_LETRAS = f.CadastroDoMes(
    natureza={**ficticio.NATUREZA, "12ABC345": "2062", "98XYZ765": "2062", "COMERCIO": "2062"}, opcao_mei=ficticio.OPCAO_MEI,
    socios={**ficticio.SOCIOS, "12ABC345": [1, "2"], "98XYZ765": [2, "2"], "COMERCIO": [1, "2"]},
    ler_razoes_sociais=lambda basicos: ficticio.razoes(
        {b: nome for b, nome in {**ficticio.RAZOES_SOCIAIS, "98XYZ765": "EMPRESA VISIVEL LTDA"}.items() if b in basicos}))


def pontuado(documento: str) -> str:
    return f"{documento[:2]}.{documento[2:5]}.{documento[5:8]}/{documento[8:12]}-{documento[12:]}"


def marca_que_sai(marca: str, **do_fornecedor) -> str | None:
    """A marca publicada do registro 1. Na mesma carga há mascarados com CNPJ de números, com letras e de raiz igual a uma palavra."""
    outros = [registro(2, niFornecedor=COM_LETRAS, nomeFornecedor="FULANO DE TAL"),
              registro(3, niFornecedor=RAIZ_DE_PALAVRA, nomeFornecedor="SICRANO DE TAL"),
              registro(4, niFornecedor=ficticio.SLU, nomeFornecedor=ficticio.NOMES_SECRETOS["slu"])]
    linhas, fornecedores = tratar([registro(1, marca=marca, **do_fornecedor), *outros], CADASTRO_COM_LETRAS)
    assert linhas[1]["marca_omitida"] is (linhas[1]["marca"] is None)
    # O que a marca ainda traz não pode parar a geração.
    assert linhas[1]["marca"] is None or fornecedores.guarda.achado(linhas[1]["marca"]) is None
    return linhas[1]["marca"]


@pytest.mark.parametrize("documento", [CPF_DA_FONTE, "***456789**"])
@pytest.mark.parametrize("marca", [CPF_DA_FONTE, "***456789**", f"CPF {CPF_DA_FONTE}", f"CPF:{CPF_DA_FONTE}/FULANO", "*** 456 789 **"])
def test_marca_com_o_documento_que_a_fonte_ja_mascarou_e_omitida(documento, marca):
    assert marca_que_sai(marca, niFornecedor=documento, nomeFornecedor="BELTRANO") is None


@pytest.mark.parametrize("marca", ["***", "MARCA *** NOVA", "***********", "**EXTRA**"])
def test_asterisco_sozinho_na_marca_nao_e_documento(marca):
    for documento in (CPF_DA_FONTE, "***********"):  # o segundo, todo encoberto, não aponta ninguém
        assert marca_que_sai(marca, niFornecedor=documento, nomeFornecedor="BELTRANO") == marca


@pytest.mark.parametrize("documento,marca", [
    *((COM_LETRAS, marca) for marca in (COM_LETRAS, pontuado(COM_LETRAS), pontuado(COM_LETRAS).lower(), f"cnpj {COM_LETRAS}", "12ABC345",
                                        "12abc345", "12.ABC.345", "marca 12.ABC.345.", "12 ABC 345", "CNPJ12ABC345",
                                        FILIAL_COM_LETRAS, pontuado(FILIAL_COM_LETRAS))),
    *((ficticio.SLU, marca) for marca in ("11222333", "11.222.333", "11 222 333", "cnpj 11222333", "raiz 11.222.333."))])
def test_marca_com_o_cnpj_ou_a_raiz_do_proprio_mascarado_e_omitida(documento, marca):
    assert marca_que_sai(marca, niFornecedor=documento, nomeFornecedor="FULANO DE TAL") is None


@pytest.mark.parametrize("marca", [COM_LETRAS, pontuado(COM_LETRAS), "12ABC345", "ref 12abc345", "12.ABC.345", FILIAL_COM_LETRAS, "11.222.333."])
def test_marca_com_o_cnpj_ou_a_raiz_de_outro_mascarado_e_omitida(marca):
    assert marca_que_sai(marca) is None


@pytest.mark.parametrize("marca", [
    "11222333",                                # em outro registro, oito algarismos são também um número qualquer
    "33444555", "33.444.555", "98.765.432",    # a raiz de quem aparece com nome e a de ninguém
    "COMERCIO", "ALIMENTO", "Comercio Exemplo", "12ABC346", "12ABC3456", "MODELO", "2026-01-15", "12.345,67"])
def test_marca_que_nao_aponta_mascarado_continua(marca):
    assert marca_que_sai(marca) == marca


@pytest.mark.parametrize("marca", [EXIBIDA_COM_LETRAS, pontuado(EXIBIDA_COM_LETRAS), "98XYZ765", "98.XYZ.765", "EMPRESA VISIVEL LTDA"])
def test_marca_com_o_cnpj_com_letras_de_quem_aparece_continua(marca):
    assert marca_que_sai(marca, niFornecedor=EXIBIDA_COM_LETRAS, nomeFornecedor="EMPRESA VISIVEL LTDA") == marca


DE_FORA = ficticio.cnpj("77QWE1230001")          # empresa que não está na carga
DE_FORA_DE_PALAVRA = ficticio.cnpj("PAPELARI0001")


@pytest.mark.parametrize("marca", [DE_FORA, DE_FORA.lower(), pontuado(DE_FORA), f"cnpj {pontuado(DE_FORA).lower()}.", DE_FORA_DE_PALAVRA,
                                   "44.555.666/0001-81", "44555666000181"])
def test_marca_com_o_cnpj_de_quem_nao_esta_na_carga_e_omitida(marca):
    assert marca_que_sai(marca) is None
    assert marca_que_sai(marca, niFornecedor=EXIBIDA_COM_LETRAS, nomeFornecedor="EMPRESA VISIVEL LTDA") is None


@pytest.mark.parametrize("marca", [
    DE_FORA[:-1] + str((int(DE_FORA[-1]) + 1) % 10),  # o dígito verificador não fecha: é um código qualquer
    "SUPERMERCADO20", "MODELO AB12", "77QWE123"])
def test_marca_parecida_com_cnpj_com_letras_continua(marca):
    assert marca_que_sai(marca) == marca


def test_marca_com_o_cnpj_com_letras_de_outro_que_aparece_continua():
    """O CNPJ com letras de quem tem nome na carga é público. O só com algarismos sai sempre, pela regra dos 11 dígitos."""
    exibida = {"niFornecedor": EXIBIDA_COM_LETRAS, "nomeFornecedor": "EMPRESA VISIVEL LTDA"}
    linhas, _ = tratar([registro(1, marca=pontuado(EXIBIDA_COM_LETRAS)), registro(2, **exibida, marca=EXIBIDA_COM_LETRAS),
                        registro(3, **exibida, marca=ficticio.DISTRIBUIDORA)], CADASTRO_COM_LETRAS)
    assert [linhas[chave]["marca"] for chave in (1, 2, 3)] == [pontuado(EXIBIDA_COM_LETRAS), EXIBIDA_COM_LETRAS, None]


@pytest.mark.parametrize("marca", ["123456789–09", "123.456.789 - 09", "123.456.789–09", "123. 456. 789-09", "123.456.789/09", "123456789/09"])
def test_marca_com_cpf_escrito_de_outro_jeito_e_omitida(marca):
    assert marca_que_sai(marca) is None


def test_marca_com_a_raiz_sai_da_linha_mantida_de_quem_perde_o_nome():
    """Na versão anterior a empresa aparecia, e a marca com a raiz dela também."""
    da_industria = {"niFornecedor": ficticio.INDUSTRIA, "nomeFornecedor": "INDUSTRIA EXEMPLO S.A."}
    linhas, _ = tratar([registro(1, marca="33444555"), registro(2, marca="OUTRA"), registro(3, marca="33444555", **da_industria)])
    mantidas = list(linhas.values())
    assert [linha["marca"] for linha in mantidas] == ["33444555", "OUTRA", "33444555"]
    novas, fornecedores = tratar([registro(4, **da_industria)])
    _, perdas = f.mascarar_mantidas(mantidas, {}, list(novas.values()), fornecedores, precos.comparavel,
                                    {"33444555": (p.UMA_PESSOA, frozenset({"DISTRIBUIDORA MODELO LTDA"}))})
    assert [(linha["marca"], linha["marca_omitida"]) for linha in mantidas] == [(None, True), ("OUTRA", False), ("33444555", False)]
    assert perdas == {"fornecedores": 1, "registros": 2, "marcas": 1}


# ---------- guarda ----------

GUARDA = f.Guarda(
    nomes_mascarados=[ficticio.NOMES_SECRETOS["pf"], f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}",
                      f"{ficticio.NOMES_SECRETOS['filial']} {ficticio.CPF}", "EXEMPLAR", "INDUSTRIA EXEMPLO"],
    documentos_mascarados=[(ficticio.SLU, m16.CNPJ_NUMERICO), (ficticio.CPF, m16.CPF), ("ESTRANGEIRO", m16.OUTRO),
                           (ficticio.PASSAPORTE, m16.OUTRO)],
    nomes_exibidos=["INDUSTRIA EXEMPLO DO NORTE SA"])


@pytest.mark.parametrize("texto,achado", [
    ("nada a declarar", None), ("fornecedor estrangeiro", None), ("fulana", None),
    ("venda de Fulana  Secreta, de Exêmplo.", "nome"),
    ("FULANA-SECRETA-DE-EXEMPLO", "nome"),
    (ficticio.NOMES_SECRETOS["mei"], "nome"),               # nome de MEI sem a raiz de CNPJ na frente
    (ficticio.NOMES_SECRETOS["filial"], "nome"),            # nome sem o CPF no fim
    ("Exemplar", "nome"), ("um exemplar do edital", None),  # nome de uma palavra só vale sozinho
    ("INDUSTRIA EXEMPLO", "nome"), ("INDUSTRIA EXEMPLO DO NORTE SA", None),  # parte do nome de quem pode aparecer
    (f"doc {ficticio.SLU}", "documento"),
    ("11.222.333/0001-" + ficticio.SLU[-2:], "documento"),
    (ficticio.PASSAPORTE.lower(), "documento"),
    ("12345678909", "documento"),                           # qualquer coisa com a forma de CPF, mesmo desconhecida
    ("0,12345678901", "documento"),
    ("1,12345678901", "documento"),
    ("11.222.333", "raiz de CNPJ"),
    ("07001405900422025", None), (ficticio.DISTRIBUIDORA, None),
    ("123 456 789 01", "documento"), ("CPF: 123 456 789 01.", "documento"),
    ("1123 456 789 01", None), ("123 456 789 012", None), ("123 456 789", None), ("33 444 555 0001 00", None),
    ("a raiz é 11.222.333.", "raiz de CNPJ"), (".11.222.333", "raiz de CNPJ"), ("CNPJ n.11.222.333", "raiz de CNPJ"),
    ("(11.222.333)", "raiz de CNPJ"), ("11.222.333.Fim", "raiz de CNPJ"),
    ("1.11.222.333", None), ("11.222.333.9", None), ("111.222.333", None), ("11.222.3334", None), ("33.444.555.", None),
    ("11222333", None),                                     # oito algarismos são também um número de registro
])
def test_guarda_reconhece_nome_e_documento_mascarados(texto, achado):
    assert GUARDA.achado(texto) == GUARDA.com().achado(texto) == achado


def test_nome_de_mascarado_dentro_do_nome_do_orgao_comprador_nao_e_vazamento():
    """A escola que homenageia alguém pode ter o nome de um fornecedor, e o do órgão é público. Fora dele, o nome continua em segredo."""
    nome = ficticio.NOMES_SECRETOS["pf"]
    escola = f"Associação da Escola {nome} da Vila Exemplo"
    linhas, fornecedores = tratar([registro(1, nomeUasg=escola, marca=escola), registro(2, marca=nome.title()),
                                   registro(3, niFornecedor=ficticio.CPF, nomeFornecedor=nome)])
    guarda = fornecedores.guarda
    assert guarda.achado(escola) is guarda.achado(f"{escola}, UASG 070014") is guarda.com().achado(escola) is None
    for texto in (nome, f"venda de {nome}", f"Escola {nome}", f"{escola} {nome}"):
        assert guarda.achado(texto) == guarda.com().achado(texto) == "nome", texto
    assert linhas[1]["marca"] is linhas[2]["marca"] is None  # na marca, o nome sai mesmo que seja o do órgão


FORMAS_DE_CPF = (
    "12345678909", "123456789-09", "123456789/09", "123456789–09", "123456789—09", "123456789 - 09",
    "123.456.789" + "-09", "123.456.789/09", "123.456.789.09", "123.456.789 - 09", "123.456.789–09", "123.456.789 — 09", "123.456.789\u201109",
    "123. 456. 789-09", "123 . 456 . 789 - 09", "123.456.789 09", "123-456-789-09",
    "123 456 789 01", "123  456  789  01", "123 456 789-09", "123\u00a0456\u00a0789\u00a009")
SEM_FORMA_DE_CPF = (
    "33.444.555/0001-81", "33444555000181", "33 444 555 0001 81", "33.444.555/0001–81", "334445550001-81",
    "R$ 123.456.789,00", "R$ 123.456.789,09", "R$ 1.123.456.789,09", "R$ 100.123.456.789,09", "123456789,09", "123456789.12",
    "1.234.567.890", "123.456.789.012", "123.456.789",
    "2026-11-30", "30/11/2026", "2026-11-13T04:06:22Z", "2025/2026", "123456/2026-10",
    "3333-4444", "91 3333-4444", "(91) 98765-4321", "91 98765 4321", "0800 123 4567", "+55 91 3333 4444",
    "10000105000012026", "07001405900422025", "0700140590042202500001", "https://pncp.gov.br/app/editais/00394452000103/2026/19688",
    "00394452000103-1-000123/2026", "110.042.490.114", "978-65-123-4567-8",
    "TENSAO 220/380/440 60 HZ", "TENSAO 110/220/380-60 HZ", "MEDIDAS 100 X 200 X 300 X 40 MM", "PNEU 175/70 R13")


@pytest.mark.parametrize("texto", FORMAS_DE_CPF)
def test_guarda_acusa_o_cpf_com_qualquer_separador(texto):
    for trecho in (texto, f"CPF: {texto}.", f"doc {texto}, de alguém", f"({texto})"):
        assert f._FORMA_DE_CPF.search(trecho) and f.Guarda().achado(trecho) == "documento"


@pytest.mark.parametrize("texto", SEM_FORMA_DE_CPF)
def test_guarda_nao_toma_outro_numero_por_cpf(texto):
    for trecho in (texto, f"ref. {texto}.", f"({texto})", f"{texto}, em 2026"):
        assert not f._FORMA_DE_CPF.search(trecho) and f.Guarda().achado(trecho) is None


def test_cnpj_com_qualquer_pontuacao_nao_tem_forma_de_cpf():
    """Dos 14 algarismos, com ou sem cada separador, nenhum pedaço passa por CPF."""
    partes = ("33", "444", "555", "0001", "81")
    for separadores in itertools.product(("", ".", " ", " . "), ("", ".", " "), ("", "/", " ", " / "), ("", "-", "–", " ", " - ")):
        texto = partes[0] + "".join(separador + parte for separador, parte in zip(separadores, partes[1:]))
        assert not f._FORMA_DE_CPF.search(texto) and p.sinal_de_uma_pessoa(nome=f"EMPRESA EXEMPLO LTDA {texto}") is None, texto


TRES_LETRAS = ficticio.cnpj("ABC123450001")       # três letras e onze algarismos: o fim tem a forma de um CPF
FILIAL_DE_TRES_LETRAS = ficticio.cnpj("ABC123450002")
TERCEIRA_LETRA = ficticio.cnpj("12A123450001")
COM_TRES_LETRAS = f.Guarda(raizes_exibidas=["ABC12345", "12A12345"])


@pytest.mark.parametrize("molde", ["{}", "../fornecedor/{}.html", "dados/fornecedor/{}.json", "CNPJ {}.", "({})", "{} e {}"])
@pytest.mark.parametrize("documento", [
    TRES_LETRAS, TRES_LETRAS.lower(), pontuado(TRES_LETRAS), f"{TRES_LETRAS[:12]}-{TRES_LETRAS[12:]}", FILIAL_DE_TRES_LETRAS, TERCEIRA_LETRA])
def test_guarda_aceita_o_cnpj_de_tres_letras_e_onze_algarismos_de_quem_aparece(molde, documento):
    texto = molde.format(documento, documento)
    assert COM_TRES_LETRAS.achado(texto) is None and COM_TRES_LETRAS.com().achado(texto) is None
    assert f.Guarda().com(raizes_exibidas=["ABC12345", "12A12345"]).achado(texto) is None


@pytest.mark.parametrize("texto", [
    "CPF12345678909", "CPF12345678909ME", "ABC12345678909", "12345678909",
    TRES_LETRAS[:-1] + str((int(TRES_LETRAS[-1]) + 1) % 10),            # a raiz é de quem aparece, mas o verificador não fecha
    f"X{TRES_LETRAS}", f"{TRES_LETRAS}ME", TRES_LETRAS[1:], TRES_LETRAS[3:],
    f"{TRES_LETRAS} CPF 12345678909", f"12345678909 {TRES_LETRAS}", f"{TRES_LETRAS}/12345678909",
    ficticio.cnpj("XYZ987650001")])                                     # CNPJ válido de quem não está na carga
def test_guarda_continua_acusando_onze_algarismos_fora_do_cnpj_de_quem_aparece(texto):
    assert COM_TRES_LETRAS.achado(texto) == COM_TRES_LETRAS.com().achado(texto) == "documento"


@pytest.mark.parametrize("segredo", [
    {"raizes_retiradas": ["ABC12345"]}, {"filiais_sem_nome": [TRES_LETRAS]},
    {"documentos_mascarados": [(TRES_LETRAS, m16.CNPJ_ALFANUMERICO)]}, {"documentos_mascarados": [(TRES_LETRAS, m16.OUTRO)]}])
@pytest.mark.parametrize("molde", ["{}", "../fornecedor/{}.html", "dados/fornecedor/{}.json"])
def test_raiz_de_quem_aparece_nao_libera_o_cnpj_de_tres_letras_em_segredo(segredo, molde):
    guarda = f.Guarda(raizes_exibidas=["ABC12345"], **segredo)
    assert guarda.achado(molde.format(TRES_LETRAS)) == guarda.com().achado(molde.format(TRES_LETRAS)) == "documento"


def test_marca_com_onze_algarismos_sai_mesmo_dentro_do_cnpj_de_quem_aparece():
    cadastro = f.CadastroDoMes(natureza={"ABC12345": "2054"}, ler_razoes_sociais=lambda _: ficticio.razoes({"ABC12345": "EMPRESA VISIVEL S.A."}))
    linhas, _ = tratar([registro(1, niFornecedor=TRES_LETRAS, nomeFornecedor="EMPRESA VISIVEL S.A.", marca=TRES_LETRAS)], cadastro)
    assert (linhas[1]["fornecedor_documento"], linhas[1]["marca"], linhas[1]["marca_omitida"]) == (TRES_LETRAS, None, True)


DE_VARIAS_FORMAS = [("***456789**", m16.MASCARADO_NA_FONTE), ("***********", m16.MASCARADO_NA_FONTE), (ficticio.PASSAPORTE, m16.OUTRO),
                    (COM_LETRAS, m16.CNPJ_ALFANUMERICO), (RAIZ_DE_PALAVRA, m16.CNPJ_ALFANUMERICO)]


@pytest.mark.parametrize("texto,achado", [
    (CPF_DA_FONTE, "documento"), ("***456789**", "documento"), (f"doc {CPF_DA_FONTE}, de alguém", "documento"),
    (f"CPF{CPF_DA_FONTE}", "documento"), (f"{CPF_DA_FONTE}/FULANO", "documento"),
    ("***.456.788-**", None), ("456.789", None), ("***", None), ("***********", None), ("/* 456.789 */", None),
    (f"**{ficticio.PASSAPORTE}**", "documento"),            # o asterisco em volta não esconde os outros documentos
    (COM_LETRAS, "documento"), (pontuado(COM_LETRAS).lower(), "documento"),
    ("12ABC345", "raiz de CNPJ"), ("raiz 12abc345.", "raiz de CNPJ"), (FILIAL_COM_LETRAS, "raiz de CNPJ"),
    ("12ABC3456", None), ("A12ABC345", None), ("12ABD345", None),
    ("COMERCIO", None), ("comercio de alimento original", None), ("CO.MER.CIO", "raiz de CNPJ"), (RAIZ_DE_PALAVRA, "documento"),
])
def test_guarda_com_documento_mascarado_na_fonte_e_cnpj_com_letras(texto, achado):
    guarda = f.Guarda(documentos_mascarados=DE_VARIAS_FORMAS)
    assert guarda.achado(texto) == guarda.com().achado(texto) == achado
    assert f.Guarda().com(documentos_mascarados=DE_VARIAS_FORMAS).achado(texto) == achado


@pytest.mark.parametrize("exibidos,mascarado,texto,achado", [
    (["SUPERMERCADO CENTRAL"], "CENTRAL DISTRIBUIDORA", "SUPERMERCADO CENTRAL DISTRIBUIDORA", "nome"),  # começa no exibido e passa dele
    (["AUTO POSTO"], "AUTO POSTO CENTRAL", "AUTO POSTO CENTRAL LTDA", "nome"),
    (["AUTO POSTO CENTRAL LTDA"], "POSTO CENTRAL", "AUTO POSTO CENTRAL LTDA", None),                    # inteiro dentro do exibido
    (["AUTO POSTO CENTRAL LTDA"], "POSTO CENTRAL", "AUTO POSTO CENTRAL LTDA E POSTO CENTRAL", "nome"),  # e de novo, fora dele
    (["AUTO POSTO", "POSTO CENTRAL LTDA"], "CENTRAL LTDA", "AUTO POSTO CENTRAL LTDA", None),            # dentro do segundo exibido
    (["AUTO POSTO"], "CENTRAL LTDA", "AUTO POSTO CENTRAL LTDA", "nome"),                                # logo depois do exibido
])
def test_nome_mascarado_so_passa_se_estiver_inteiro_dentro_de_um_exibido(exibidos, mascarado, texto, achado):
    assert f.Guarda(nomes_mascarados=[mascarado], nomes_exibidos=exibidos).achado(texto) == achado


class Referencia:
    """A regra da `Guarda` sem atalho nenhum: passa todas as expressões e compara cada posição do texto com todos os nomes.

    `com` só junta os dados e refaz tudo, então não tem como mudar a original.
    """

    CAMPOS = ("nomes_mascarados", "documentos_mascarados", "nomes_exibidos", "raizes_retiradas", "filiais_sem_nome", "raizes_exibidas")

    def __init__(self, **dados):
        self.dados = {campo: [*dados.get(campo, ())] for campo in self.CAMPOS}
        self.mascarados = self._nomes(variante for nome in self.dados["nomes_mascarados"] for variante in (
            f._palavras(nome), f._sem_digitos_nas_pontas(f._palavras(nome)), f._sem_documento(nome)))
        self.exibidos = self._nomes(f._palavras(nome) for nome in self.dados["nomes_exibidos"])
        apontam = [(documento, forma) for documento, forma in self.dados["documentos_mascarados"] if f._aponta_alguem(documento)]
        self.com_asteriscos = {documento for documento, _ in apontam if "*" in documento}
        self.documentos = {documento for documento, _ in apontam if "*" not in documento} | {*self.dados["filiais_sem_nome"]}
        self.retiradas = {*self.dados["raizes_retiradas"]}
        self.raizes = self.retiradas | {documento[:8] for documento, forma in apontam if forma in m16.FORMAS_DE_CNPJ}
        self.das_filiais = {documento[:8] for documento in self.dados["filiais_sem_nome"]} - {*self.dados["raizes_exibidas"]}

    @staticmethod
    def _nomes(listas) -> list[list[str]]:
        return [palavras for palavras in listas if palavras and len("".join(palavras)) >= m16.TAMANHO_MINIMO_PARA_VARRER]

    def com(self, **mais):
        return Referencia(**{campo: [*self.dados[campo], *mais.get(campo, ())] for campo in self.CAMPOS})

    @staticmethod
    def tamanho_em(nomes: list[list[str]], palavras: list[str], inicio: int) -> int:
        return max([len(nome) for nome in nomes
                    if palavras[inicio:inicio + len(nome)] == nome and (len(nome) > 1 or len(palavras) == 1)], default=0)

    def _secreta(self, raiz: str) -> bool:
        return raiz in self.raizes or raiz in self.das_filiais

    def _publico(self, cnpj: re.Match) -> bool:
        raiz, documento = "".join(cnpj.groups()), normalizar_documento(cnpj[0])
        return (raiz in self.dados["raizes_exibidas"] and p.cnpj_em_texto(documento) and not self._secreta(raiz)
                and documento not in self.documentos)

    def achado(self, texto: str) -> str | None:
        maiusculo = texto.upper()
        cnpjs = [*f._CNPJ_NO_TEXTO.finditer(maiusculo)]
        publicos = [cnpj.span() for cnpj in cnpjs if self._publico(cnpj)]
        if any(not any(inicio <= cpf.start() and cpf.end() <= fim for inicio, fim in publicos)
               for cpf in p.FORMA_DE_CPF.finditer(maiusculo)):
            return "documento"
        if any(re.sub("[./-]", "", trecho) in self.documentos for trecho in f._DOCUMENTO.findall(maiusculo)):
            return "documento"
        if any(documento in normalizar_documento(maiusculo) for documento in self.com_asteriscos):
            return "documento"
        if any("".join(cnpj.groups()) in self.retiradas for cnpj in cnpjs):
            return "documento"
        if any(self._secreta(raiz.replace(".", "")) for raiz in f._RAIZ_PONTUADA.findall(maiusculo) + f._RAIZ_MISTA.findall(maiusculo)):
            return "raiz de CNPJ"
        palavras = f._palavras(texto)
        fins = [i + self.tamanho_em(self.exibidos, palavras, i) for i in range(len(palavras))]
        for i in range(len(palavras)):
            tamanho = self.tamanho_em(self.mascarados, palavras, i)
            if tamanho and i + tamanho > max(fins[:i + 1]):
                return "nome"
        return None


SO_LETRAS = "PASSAPORTEXYZ"                       # documento estrangeiro sem algarismo nenhum
DA_RETIRADA = ficticio.cnpj("45DEF6780001")
CPF_EM_OUTRA_ESCRITA = "".join(chr(0x660 + int(algarismo)) for algarismo in ficticio.CPF)  # algarismos arábico-índicos
VOCABULARIO = ("AUTO", "POSTO", "CENTRAL", "LTDA", "NORTE", "COMERCIO", "SUPERMERCADO")
NOMES_SOBREPOSTOS = ("AUTO POSTO", "AUTO POSTO CENTRAL", "AUTO POSTO CENTRAL LTDA", "POSTO CENTRAL", "CENTRAL LTDA", "COMERCIO",
                     "SUPERMERCADO", "SUPERMERCADO CENTRAL", "CENTRAL DISTRIBUIDORA", f"AUTO NORTE {ficticio.CPF} ME", "POSTO 1")
SEGREDOS = {
    "documentos_mascarados": [(SO_LETRAS, m16.OUTRO), ("***456789**", m16.MASCARADO_NA_FONTE), ("***ABCDEF**", m16.MASCARADO_NA_FONTE),
                              ("***********", m16.MASCARADO_NA_FONTE), ("ESTRANGEIRO", m16.OUTRO), (ficticio.CPF, m16.CPF),
                              (ficticio.SLU, m16.CNPJ_NUMERICO), (COM_LETRAS, m16.CNPJ_ALFANUMERICO), (RAIZ_DE_PALAVRA, m16.CNPJ_ALFANUMERICO)],
    "raizes_retiradas": ["45DEF678", "22333444"],
    "filiais_sem_nome": [ficticio.DISTRIBUIDORA, EXIBIDA_COM_LETRAS, TRES_LETRAS],
    "raizes_exibidas": ["33444555", "ABC12345", "12A12345", "45DEF678"]}
TRECHOS_COM_DOCUMENTO = (
    SO_LETRAS, SO_LETRAS.lower(), "PASSAPORTE-XYZ", CPF_DA_FONTE, "***.ABC.DEF-**", "***", "***********", "ESTRANGEIRO",
    ficticio.CPF, "123.456.789" + "-09", "123 456 789 01", CPF_EM_OUTRA_ESCRITA, "50 m²",
    ficticio.SLU, pontuado(ficticio.SLU), "11.222.333", "11222333", COM_LETRAS, pontuado(COM_LETRAS).lower(), "12.ABC.345", "12abc345",
    FILIAL_COM_LETRAS, RAIZ_DE_PALAVRA, "CO.MER.CIO", DA_RETIRADA, pontuado(DA_RETIRADA), "45.DEF.678", "22.333.444/0001-00",
    ficticio.DISTRIBUIDORA, "33.444.555", ficticio.INDUSTRIA, EXIBIDA_COM_LETRAS, "98XYZ765", "98.XYZ.765", TRES_LETRAS, FILIAL_DE_TRES_LETRAS,
    TERCEIRA_LETRA, "ABC12345", "2026-01-15", "12.345,67", "...")


def _frase(sorteio: random.Random) -> str:
    """Uma a oito palavras do vocabulário, às vezes com a pontuação, a caixa e o acento de um texto comum."""
    palavras = [sorteio.choice((*VOCABULARIO, "Distribuidora", "comércio", "Pôsto")) for _ in range(sorteio.randint(1, 8))]
    return sorteio.choice((" ", " ", ", ", "-")).join(palavras)


def _conferir(guarda: f.Guarda, referencia: Referencia, textos: list[str]) -> set:
    """A guarda e a referência dizem o mesmo de cada texto e de cada posição dele. Devolve o que foi achado."""
    vistos = set()
    for texto in textos:
        esperado, palavras = referencia.achado(texto), f._palavras(texto)
        assert guarda.achado(texto) == esperado, texto
        for i in range(len(palavras)):
            assert guarda._mascarados.tamanho_em(palavras, i) == referencia.tamanho_em(referencia.mascarados, palavras, i), (texto, i)
            assert guarda._exibidos.tamanho_em(palavras, i) == referencia.tamanho_em(referencia.exibidos, palavras, i), (texto, i)
        vistos.add(esperado)
    return vistos


@pytest.mark.parametrize("semente", range(40))
def test_guarda_acha_os_mesmos_nomes_que_a_comparacao_com_todos(semente):
    """Nomes que são prefixo, pedaço ou continuação uns dos outros, sorteados entre os mascarados e os exibidos."""
    sorteio = random.Random(semente)
    nomes = {campo: sorteio.sample(NOMES_SOBREPOSTOS, sorteio.randint(*quantos)) + [_frase(sorteio) for _ in range(3)]
             for campo, quantos in (("nomes_mascarados", (3, 7)), ("nomes_exibidos", (1, 4)))}
    textos = [*NOMES_SOBREPOSTOS, "", *(_frase(sorteio) for _ in range(150))]
    assert _conferir(f.Guarda(**nomes), Referencia(**nomes), textos) >= {None, "nome"}


@pytest.mark.parametrize("campos", [
    campos for quantos in range(len(SEGREDOS) + 1) for campos in itertools.combinations(SEGREDOS, quantos)])
def test_guarda_acha_os_mesmos_documentos_com_cada_combinacao_de_segredos(campos):
    """Cada parte da guarda vazia ou não: o que uma dispensa de procurar não pode dispensar outra."""
    dados = {"nomes_mascarados": ["AUTO POSTO CENTRAL"], "nomes_exibidos": ["AUTO POSTO CENTRAL LTDA"],
             **{campo: SEGREDOS[campo] for campo in campos}}
    textos = [molde.format(trecho) for trecho in TRECHOS_COM_DOCUMENTO
              for molde in ("{}", "doc {}, de alguém", "({})", "X{}", "{}ME", "auto posto central {}", "Auto Posto Central Ltda {}")]
    assert _conferir(f.Guarda(**dados), Referencia(**dados), textos) >= {None, "nome", "documento"}


@pytest.mark.parametrize("semente", range(15))
def test_guarda_com_mais_segredos_acha_o_mesmo_e_nao_muda_a_original(semente):
    sorteio = random.Random(semente)

    def parte() -> dict:
        nomes = {campo: sorteio.sample(NOMES_SOBREPOSTOS, 3) + [_frase(sorteio)] for campo in ("nomes_mascarados", "nomes_exibidos")}
        return nomes | {campo: sorteio.sample(valores, sorteio.randint(0, len(valores))) for campo, valores in SEGREDOS.items()}

    inicial = parte()
    textos = [*NOMES_SOBREPOSTOS, *TRECHOS_COM_DOCUMENTO, *(_frase(sorteio) for _ in range(60)),
              *(f"{_frase(sorteio)} {sorteio.choice(TRECHOS_COM_DOCUMENTO)}" for _ in range(60))]
    cadeia = [(f.Guarda(**inicial), Referencia(**inicial))]
    for _ in range(3):
        mais = {campo: valores for campo, valores in parte().items() if campo != "raizes_retiradas"}
        cadeia.append(tuple(anterior.com(**mais) for anterior in cadeia[-1]))
    cadeia.append(tuple(anterior.com(**mais) for anterior in cadeia[0]))  # outra a partir da mesma
    for guarda, referencia in cadeia:  # conferidas só no fim: o que veio depois não pode aparecer nas de antes
        _conferir(guarda, referencia, textos)


def test_guarda_sem_segredo_nao_acha_nome():
    assert _conferir(f.Guarda(), Referencia(), [*NOMES_SOBREPOSTOS, "", "...", "COMERCIO LTDA"]) == {None, "documento"}


# ---------- quem fornece ----------

def test_lista_conta_fornecedores_distintos_e_parcela_dos_precos():
    linhas, fornecedores = tratar(ficticio.registros())
    do_codigo = [linha for linha in linhas.values() if linha["codigo"] == 100 and precos.comparavel(linha)]
    lista = f.quem_fornece(do_codigo, fornecedores)
    total = len(do_codigo)
    por_classe = {linha["classe"]: (linha["fornecedores"], linha["precos"]) for linha in lista["sem_nome"]}
    assert por_classe == {
        p.PESSOA_FISICA: (2, 3),        # a mesma pessoa em dois preços e uma sem documento
        p.MEI: (3, 3), p.UMA_PESSOA: (1, 1), p.SEM_CONFIRMACAO: (1, 1),
        p.ESTRANGEIRO: (3, 3),          # a palavra ESTRANGEIRO não aponta um só: cada registro conta como um
        p.NAO_RECONHECIDO: (1, 1),
        p.NAO_IDENTIFICADO: (2, 2)}     # documento ausente, idem
    assert [linha["classe"] for linha in lista["sem_nome"]] == [c for c in p.MASCARADOS if c in por_classe]
    com_nome = {linha["documento"]: linha["precos"] for linha in lista["com_nome"]}
    assert com_nome == {ficticio.DISTRIBUIDORA: 34, ficticio.INDUSTRIA: 5, ficticio.HOSTIL: 1}
    assert lista["precos"] == total == sum(com_nome.values()) + sum(n for _, n in por_classe.values())
    assert lista["fornecedores"] == 3 + sum(n for n, _ in por_classe.values())
    for linha in lista["com_nome"] + lista["sem_nome"]:
        assert linha["parcela"] == round(linha["precos"] / total, 4)
    assert lista["demais_com_nome"] is None


def test_lista_ordena_por_precos_e_soma_quem_passa_do_limite():
    linhas, fornecedores = tratar(ficticio.registros())
    do_codigo = [linha for linha in linhas.values() if linha["codigo"] == 100 and precos.comparavel(linha)]
    lista = f.quem_fornece(do_codigo, fornecedores, limite=1)
    assert [linha["documento"] for linha in lista["com_nome"]] == [ficticio.DISTRIBUIDORA]
    assert lista["demais_com_nome"] == {"fornecedores": 2, "precos": 6, "parcela": round(6 / len(do_codigo), 4)}


def test_lista_nao_traz_nada_que_ligue_a_um_mascarado():
    linhas, fornecedores = tratar(ficticio.registros())
    lista = f.quem_fornece([linha for linha in linhas.values() if precos.comparavel(linha)], fornecedores)
    for linha in lista["sem_nome"]:
        assert set(linha) == {"classe", "fornecedores", "precos", "parcela"}
    assert not any(segredo in str(lista) for segredo in ficticio.DOCUMENTOS_SECRETOS + ficticio.PALAVRAS_SECRETAS)


# ---------- cadastro em disco ----------

def _cadastro_em_disco(monkeypatch, conferido, socios):
    partes = {m16.CONFERENCIA: {"interesse": conferido, "natureza": ficticio.NATUREZA, "opcao_mei": ficticio.OPCAO_MEI,
                                "basicos_repetidos_em_empresas": ["55666777"]},
              m16.SOCIOS: {"interesse": socios, "contagem": ficticio.SOCIOS}, m15.MANIFESTO: {}}
    monkeypatch.setattr(m15, "_ler_json", lambda caminho, passo: partes[caminho])


def test_cadastro_local_para_quando_falta_fornecedor_no_cruzamento(monkeypatch):
    registros = precos.juntar([[registro(1), registro(2, niFornecedor=ficticio.INDUSTRIA)]])["registros"]
    todos = ["33444555", "22333444"]
    for conferido, socios in ((todos[:1], todos), (todos, todos[:1])):
        _cadastro_em_disco(monkeypatch, conferido, socios)
        with pytest.raises(f.CruzamentoIncompleto) as erro:
            f.cadastro_local(registros)
        assert "22333444" not in str(erro.value)
    _cadastro_em_disco(monkeypatch, todos, todos)
    cadastro = f.cadastro_local(registros)
    assert (cadastro.mes, cadastro.repetidos, cadastro.socios) == (m15.MES, frozenset({"55666777"}), ficticio.SOCIOS)
