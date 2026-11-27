"""Normalização e validação de CNPJ numérico e alfanumérico. Documentos fictícios, salvo o exemplo
publicado pela Receita para o CNPJ alfanumérico (12.ABC.345/01DE-35)."""
import pytest

from investigacao import documento as d

EXEMPLO_DA_RECEITA = "12.ABC.345/01DE-35"


def test_exemplo_da_receita_e_valido():
    assert d.normalizar_documento(EXEMPLO_DA_RECEITA) == "12ABC34501DE35"
    assert d.digitos_verificadores_cnpj("12ABC34501DE") == "35"
    assert d.cnpj_valido(EXEMPLO_DA_RECEITA)


def test_cnpj_numerico_antigo_continua_valido():
    assert d.cnpj_valido("11.222.333/0001-81") and d.cnpj_valido("11222333000181")
    assert d.digitos_verificadores_cnpj("112223330001") == "81"


@pytest.mark.parametrize("errado", ["12.ABC.345/01DE-36", "12.ABC.345/01DE-53", "11.222.333/0001-82"])
def test_digito_verificador_errado_e_invalido(errado):
    assert d.tem_formato_de_cnpj(errado) and not d.cnpj_valido(errado)


def test_letra_minuscula_vira_maiuscula():
    assert d.normalizar_documento("12.abc.345/01de-35") == "12ABC34501DE35"
    assert d.cnpj_valido("12.abc.345/01de-35")


@pytest.mark.parametrize("invalido", [
    "abc11222333000181",       # letras a mais: não podem sumir e deixar um CNPJ numérico
    "ABC11222333000181",
    "12ABC34501DEA5",          # letra num dígito verificador
    "12ABC34501DE3",           # 13 posições
    "12ABC34501DE35\n",        # quebra de linha não é separador
    "12\tABC34501DE35",
    "12_ABC34501DE35",
    "12ÀBC34501DE35",          # letra acentuada
    "00.000.000/0000-00",      # zerado: fecha a conta do verificador, mas não é CNPJ
    "00000000000000",
    "12ABC34501DE3５",         # dígito de largura cheia
    "", None,
])
def test_qualquer_outro_caractere_torna_o_documento_invalido(invalido):
    assert not d.cnpj_valido(invalido)


def test_normalizacao_tira_so_ponto_barra_hifen_e_espaco():
    assert d.normalizar_documento(" 11.222.333 / 0001-81 ") == "11222333000181"
    assert d.normalizar_documento("11,222,333") == "11,222,333"
    assert d.normalizar_documento(None) == "" and d.normalizar_documento(11222333000181) == "11222333000181"


def test_cpf_continua_com_onze_digitos():
    # CPF formatado não entra em linha versionada; o fictício vai só com dígitos.
    assert d.tem_formato_de_cpf("00011122233")
    assert not d.tem_formato_de_cpf("0001112223A") and not d.tem_formato_de_cpf("0001112223")


@pytest.mark.parametrize("base", ["12ABC34501D", "12abc34501de", "12ABC34501D!"])
def test_base_fora_do_formato_e_recusada(base):
    with pytest.raises(ValueError):
        d.digitos_verificadores_cnpj(base)


@pytest.mark.parametrize("estranho,ascii_", [("ß", "SS"), ("ı", "I"), ("ﬁ", "FI"), ("ſ", "S")])
def test_so_letras_de_a_a_z_viram_maiusculas(estranho, ascii_):
    # Monta um CNPJ que seria válido se o caractere estranho virasse letra ASCII ao subir a caixa.
    base = ("12A" + ascii_ + "34501DE")[:12].ljust(12, "0")
    valido = base + d.digitos_verificadores_cnpj(base)
    disfarcado = valido.replace(ascii_, estranho, 1)
    assert d.cnpj_valido(valido) and disfarcado != valido
    assert disfarcado.upper() == valido  # o str.upper() do Python aceitaria o disfarce
    assert d.normalizar_documento(disfarcado) == disfarcado
    assert not d.cnpj_valido(disfarcado)


def test_base_zerada_e_o_unico_cnpj_de_um_caractere_repetido_que_fecha_a_conta():
    repetidos = [c * 12 for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"]
    fecham = [base for base in repetidos if d.digitos_verificadores_cnpj(base) == base[:2]]
    assert fecham == ["0" * 12]
