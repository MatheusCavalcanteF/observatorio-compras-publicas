"""Testes da leitura de Empresas e Simples e do perfil de forma dos arquivos do CNPJ.

Sem rede e com registros fictícios. Os nomes abaixo são inventados; os testes conferem que nenhum
deles sai da leitura nem do perfil.
"""
import io
import json
import zipfile

import pytest

from investigacao import cadastro_cnpj as cad

NOMES = ("FULANA DE EXEMPLO", "MERCADO EXEMPLO LTDA", "JOSÉ EXEMPLO")


def zip_com(conteudo: bytes) -> bytes:
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", compression=zipfile.ZIP_DEFLATED) as arquivo:
        arquivo.writestr("K3241.K03200Y0.D61115.EMPRECSV", conteudo)
    return saida.getvalue()


def empresa(cnpj, natureza="2062", nome="MERCADO EXEMPLO LTDA", qualificacao="49", capital="1000,00", porte="01",
            ente=""):
    return ";".join(f'"{c}"' for c in (cnpj, nome, natureza, qualificacao, capital, porte, ente)) + "\r\n"


def simples(cnpj, opcao_mei="N", opcao_simples="S", datas=("20200101", "00000000", "00000000", "00000000")):
    celulas = (cnpj, opcao_simples, datas[0], datas[1], opcao_mei, datas[2], datas[3])
    return ";".join(f'"{c}"' for c in celulas) + "\r\n"


EMPRESAS = (empresa("11222333") + empresa("44555666", "2135", "FULANA DE EXEMPLO 12345678901")
            + empresa("12ABC345", "2240") + empresa("77888999", "1031", "MUNICIPIO EXEMPLO", ente="EXEMPLO - UF"))
SIMPLES = simples("44555666", "S") + simples("11222333", "N") + simples("99000111", "")


def test_empresas_devolve_so_a_natureza_dos_cnpjs_de_interesse():
    resultado = cad.ler_empresas([zip_com(EMPRESAS.encode("latin-1"))], {"11222333", "44555666", "12ABC345", "55555555"})
    assert resultado == {"11222333": "2062", "44555666": "2135", "12ABC345": "2240"}


def test_simples_devolve_a_opcao_pelo_mei_dos_cnpjs_de_interesse():
    resultado = cad.ler_simples([zip_com(SIMPLES.encode("latin-1"))], {"44555666", "11222333", "99000111", "55555555"})
    assert resultado == {"44555666": "S", "11222333": "N", "99000111": ""}


def test_perfil_de_empresas_conta_formas_sem_texto():
    perfil = cad.Perfil()
    cad.ler_empresas([zip_com((EMPRESAS + empresa("33444555", porte="07", capital="mil")).encode("latin-1"))],
                     set(), perfil=perfil)
    resumo = perfil.resumo()
    assert resumo["linhas"] == 5
    assert resumo["campos"]["natureza_juridica"] == {"1031": 1, "2062": 2, "2135": 1, "2240": 1}
    assert resumo["campos"]["porte"] == {"01": 4, "outro": 1}
    assert resumo["campos"]["capital_social"] == {"no formato": 4, "outro": 1}
    assert resumo["campos"]["ente_federativo"] == {"preenchido": 1, "vazio": 4}
    assert (resumo["linhas_com_letra_no_cnpj_basico"], resumo["cnpjs_basicos_distintos_com_letra"]) == (1, 1)
    texto = json.dumps(resumo, ensure_ascii=False)
    assert not any(nome in texto for nome in NOMES) and "12ABC345" not in texto and "EXEMPLO" not in texto


def test_perfil_do_simples_conta_opcoes_e_formas_de_data():
    perfil = cad.Perfil()
    conteudo = SIMPLES + simples("22333444", "S", "X", ("2020-01-01", "", "00000000", "20250101"))
    cad.ler_simples([zip_com(conteudo.encode("latin-1"))], set(), perfil=perfil)
    campos = perfil.resumo()["campos"]
    assert campos["opcao_pelo_mei"] == {"": 1, "N": 1, "S": 2}
    assert campos["opcao_pelo_simples"] == {"S": 3, "outro": 1}
    assert campos["data_de_opcao_pelo_simples"] == {"no formato": 3, "outro": 1}
    assert campos["data_de_exclusao_do_simples"] == {"00000000": 3, "vazio": 1}
    assert campos["data_de_exclusao_do_mei"] == {"00000000": 3, "no formato": 1}


@pytest.mark.parametrize("linha,motivo", [
    (empresa("11222333", "206"), "natureza jurídica sem 4 dígitos"),
    (empresa("11222333", "20620"), "natureza jurídica sem 4 dígitos"),
    (empresa("11222333", "206-2"), "natureza jurídica sem 4 dígitos"),
    (empresa("11222333", ""), "natureza jurídica sem 4 dígitos"),
    (empresa("1122233", "2062"), "CNPJ básico fora do formato"),
    (empresa("11abc333", "2062"), "CNPJ básico fora do formato"),
    (empresa("11222³33", "2062"), "CNPJ básico fora do formato"),
    ('"11222333";"FULANA DE EXEMPLO";"2062";"49";"1000,00";"01"\r\n', r"\(6 colunas\)"),
    ('"11222333";"FULANA DE EXEMPLO";"2062";"49";"1000,00";"01";"";"x"\r\n', r"\(8 colunas\)"),
])
def test_empresas_fora_do_leiaute_para_com_numero_da_linha_sem_conteudo(linha, motivo):
    with pytest.raises(cad.ArquivoInvalido, match=motivo) as erro:
        cad.ler_empresas([zip_com((empresa("44555666") + linha).encode("latin-1"))], {"11222333"},
                         nome="Empresas3.zip")
    mensagem = str(erro.value)
    assert mensagem.startswith("Linha 2 de Empresas3.zip")
    assert "FULANA" not in mensagem and "11222" not in mensagem and erro.value.__cause__ is None


@pytest.mark.parametrize("opcao", ["X", "s", "SIM", "1"])
def test_simples_com_opcao_pelo_mei_fora_de_s_n_e_vazio_para(opcao):
    with pytest.raises(cad.ArquivoInvalido, match="Linha 2 de Simples.zip.*opção pelo MEI"):
        cad.ler_simples([zip_com((simples("11222333") + simples("44555666", opcao)).encode("latin-1"))], set(),
                        nome="Simples.zip")


def test_mesmo_cnpj_com_outro_valor_no_mesmo_arquivo_para():
    repetido = empresa("11222333") + empresa("11222333", "2135")
    with pytest.raises(cad.ArquivoInvalido, match="Linha 2 de Empresas.*repetido com outro valor"):
        cad.ler_empresas([zip_com(repetido.encode("latin-1"))], {"11222333"})
    # Repetido com o mesmo valor, ou fora do interesse, só entra na contagem de repetidos.
    vistos = cad.Vistos()
    assert cad.ler_empresas([zip_com((empresa("11222333") * 2).encode("latin-1"))], {"11222333"},
                            vistos=vistos) == {"11222333": "2062"}
    assert vistos.repetidos == 1


def test_com_vistos_o_repetido_com_outra_natureza_nao_para_e_fica_marcado():
    # Decisão de 28/11/2026: quem chama mascara o repetido como sem confirmação.
    repetido = empresa("44555666") + empresa("11222333") + empresa("11222333", "2135", porte="05")
    vistos = cad.Vistos()
    assert cad.ler_empresas([zip_com(repetido.encode("latin-1"))], {"11222333", "44555666"}, vistos=vistos) == {
        "11222333": "2062", "44555666": "2062"}
    assert vistos.basicos_repetidos == {"11222333"} and vistos.repetidos == 1
    # Repetido em outro arquivo também fica marcado.
    cad.ler_empresas([zip_com(empresa("44555666", "2054").encode("latin-1"))], {"44555666"}, vistos=vistos)
    assert vistos.basicos_repetidos == {"11222333", "44555666"}


def test_simples_com_opcao_diferente_para_mesmo_com_vistos():
    repetido = simples("11222333", "S") + simples("11222333", "N")
    with pytest.raises(cad.ArquivoInvalido, match="Linha 2 de Simples.*repetido com outro valor"):
        cad.ler_simples([zip_com(repetido.encode("latin-1"))], {"11222333"}, vistos=cad.Vistos(None))


@pytest.mark.parametrize("teto", [0, 1, 3])
def test_teto_de_repetidos_para_com_erro_claro(teto):
    conteudo = "".join(empresa(f"1122233{i}") * 2 for i in range(teto + 1)).encode("latin-1")
    with pytest.raises(cad.ArquivoInvalido, match=rf"Mais de {teto} CNPJs básicos repetidos em Empresas") as erro:
        cad.ler_empresas([zip_com(conteudo)], set(), vistos=cad.Vistos(teto, rotulo="em Empresas"))
    assert "1122233" not in str(erro.value)
    # No teto exato, a leitura vai até o fim.
    conteudo = "".join(empresa(f"1122233{i}") * 2 for i in range(teto)).encode("latin-1")
    vistos = cad.Vistos(teto)
    cad.ler_empresas([zip_com(conteudo + empresa("99999999").encode("latin-1"))], set(), vistos=vistos)
    assert len(vistos.basicos_repetidos) == teto


def test_teto_de_repetidos_padrao_e_configuravel():
    assert cad.TETO_DE_REPETIDOS == 100 and cad.Vistos().teto_de_repetidos == 100
    sem_teto = cad.Vistos(None)
    for i in range(150):
        sem_teto.marcar(f"{i:08d}")
        sem_teto.marcar(f"{i:08d}")
    assert len(sem_teto.basicos_repetidos) == 150
    for invalido in (-1, 1.5, "100", True):
        with pytest.raises(ValueError):
            cad.Vistos(invalido)


def test_vistos_acha_repetido_entre_arquivos_numerico_e_alfanumerico():
    vistos = cad.Vistos()
    cad.ler_empresas([zip_com(EMPRESAS.encode("latin-1"))], set(), vistos=vistos)
    assert vistos.repetidos == 0
    cad.ler_empresas([zip_com((empresa("12ABC345") + empresa("77888999") + empresa("00000001")).encode("latin-1"))],
                     set(), vistos=vistos)
    assert vistos.repetidos == 2
    assert vistos.marcar("99999999") is False and vistos.marcar("99999999") is True
    assert vistos.marcar("00000000") is False and vistos.marcar("00000000") is True


def test_linhas_dos_repetidos_saem_com_numero_e_impressao_sem_texto():
    conteudo = (empresa("11222333") + empresa("44555666") + empresa("11222333") + empresa("44555666", porte="05")
                + empresa("44555666", nome="OUTRO NOME EXEMPLO", porte="05")).encode("latin-1")
    vistos = cad.Vistos()
    cad.ler_empresas([zip_com(conteudo)], set(), vistos=vistos)
    assert vistos.repetidos == 3 and vistos.basicos_repetidos == {"11222333", "44555666"}
    achados = cad.linhas_dos_cnpjs([zip_com(conteudo)], frozenset({"44555666"}), "Empresas0.zip", cad.COLUNAS_EMPRESAS)
    assert [a["linha"] for a in achados] == [2, 4, 5]
    diferentes = [i for i in range(cad.COLUNAS_EMPRESAS) if len({a["impressoes"][i] for a in achados}) > 1]
    assert diferentes == [1, 5]  # razão social e porte
    texto = json.dumps(achados)
    assert "EXEMPLO" not in texto and "2062" not in texto


@pytest.mark.parametrize("leitor", [cad.ler_empresas, cad.ler_simples])
@pytest.mark.parametrize("conteudo", [b"", b"\r\n"])
def test_arquivo_sem_nenhuma_linha_e_recusado(leitor, conteudo):
    with pytest.raises(cad.ArquivoInvalido, match="sem nenhuma linha"):
        leitor([zip_com(conteudo)], set())


@pytest.mark.parametrize("leitor", [cad.ler_empresas, cad.ler_simples])
def test_interesse_precisa_ser_conjunto_de_cnpj_basico(leitor):
    with pytest.raises(ValueError):
        leitor([zip_com(EMPRESAS.encode("latin-1"))], {"11222333000181"})


# --- Codificação: conferida pela forma dos bytes ---

def test_latin1_com_acento_nao_e_utf8_valido():
    perfil = cad.Perfil()
    conteudo = empresa("11222333", nome="JOSÉ EXEMPLO AÇÃO").encode("latin-1")
    cad.ler_empresas([zip_com(conteudo)], set(), perfil=perfil)
    assert perfil.bytes == len(conteudo) and perfil.bytes_fora_do_ascii == 3
    assert perfil.valido_em_utf8 is False and perfil.bytes_de_controle_c1 == 0 and perfil.bytes_nulos == 0


def test_utf8_c1_e_nulo_sao_contados():
    perfil = cad.Perfil()
    conteudo = empresa("11222333", nome="JOSÉ EXEMPLO").encode("utf-8")
    cad.ler_empresas([zip_com(conteudo)], set(), perfil=perfil)
    assert perfil.valido_em_utf8 is True and perfil.bytes_fora_do_ascii == 2
    perfil = cad.Perfil()
    conteudo = empresa("11222333", nome="EXEMPLO \x96 \x00 LTDA").encode("latin-1")
    cad.ler_empresas([zip_com(conteudo)], set(), perfil=perfil)
    assert (perfil.bytes_de_controle_c1, perfil.bytes_nulos) == (1, 1)


def test_utf8_cortado_no_fim_nao_e_valido():
    perfil = cad.Perfil()
    conteudo = empresa("11222333").encode("latin-1") + "É".encode("utf-8")[:1]
    with pytest.raises(cad.ArquivoInvalido):
        cad.ler_empresas([zip_com(conteudo)], set(), perfil=perfil)
    assert perfil.valido_em_utf8 is False


# --- Perfil do arquivo de sócios ---

def socio(cnpj, tipo="2", qualificacao="49", nome="FULANA DE EXEMPLO"):
    celulas = (cnpj, tipo, nome, "***111222**", qualificacao, "20200101", "", "***000000**", "", "00", "5")
    return ";".join(f'"{c}"' for c in celulas) + "\r\n"


def test_perfil_de_socios_conta_tipos_qualificacoes_e_cnpj_com_letra():
    conteudo = (socio("11222333") + socio("11222333", "1", "22", "MERCADO EXEMPLO LTDA") + socio("12ABC345", "3", "77")
                + socio("12ABC345", "2", "5") + socio("44555666", "2", "05")).encode("latin-1")
    perfil = cad.Perfil()
    contagem = cad.contar_socios([zip_com(conteudo)], {"12ABC345"}, perfil=perfil)
    assert contagem == {"12ABC345": (0, cad.TIPO_INDETERMINADO)}
    resumo = perfil.resumo()
    assert resumo["linhas"] == 5
    assert resumo["campos"]["tipo_de_socio"] == {"1": 1, "2": 3, "3": 1}
    assert resumo["campos"]["qualificacao"] == {"05": 2, "22": 1, "49": 1, "fora da tabela": 1}
    assert resumo["campos"]["qualificacao_fora_da_tabela"] == {"77": 1}
    assert (resumo["linhas_com_letra_no_cnpj_basico"], resumo["cnpjs_basicos_distintos_com_letra"]) == (2, 1)
    texto = json.dumps(resumo, ensure_ascii=False)
    assert "FULANA" not in texto and "111222" not in texto and "12ABC345" not in texto


def test_perfil_acumula_varios_arquivos():
    perfil = cad.Perfil()
    for _ in range(2):
        cad.contar_socios([zip_com(socio("12ABC345").encode("latin-1"))], set(), perfil=perfil)
    resumo = perfil.resumo()
    assert (resumo["linhas"], resumo["linhas_com_letra_no_cnpj_basico"], resumo["cnpjs_basicos_distintos_com_letra"]) == (
        2, 2, 1)


def test_somar_perfis_da_o_mesmo_que_ler_tudo_num_so():
    primeiro, segundo, junto = cad.Perfil(), cad.Perfil(), cad.Perfil()
    a = (socio("12ABC345") + socio("11222333", "1", "22")).encode("latin-1")
    b = (socio("12ABC345", "3", "77") + socio("98XYZ765")).encode("latin-1") + "É".encode("utf-8")[:0]
    cad.contar_socios([zip_com(a)], set(), perfil=primeiro)
    cad.contar_socios([zip_com(b)], set(), perfil=segundo)
    cad.contar_socios([zip_com(a)], set(), perfil=junto)
    cad.contar_socios([zip_com(b)], set(), perfil=junto)
    primeiro.somar(segundo)
    assert primeiro.resumo() == junto.resumo()
    assert primeiro.resumo()["cnpjs_basicos_distintos_com_letra"] == 2
    latin = cad.Perfil()
    cad.contar_socios([zip_com(socio("11222333", nome="JOSÉ EXEMPLO").encode("latin-1"))], set(), perfil=latin)
    primeiro.somar(latin)
    assert primeiro.valido_em_utf8 is False
