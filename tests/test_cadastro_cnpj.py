"""Testes da leitura em fluxo do arquivo de sócios. Sem rede, com sócios fictícios.

Os nomes e documentos abaixo são inventados; o teste confere que nenhum deles sai da leitura.
"""
import io
import json
import struct
import zipfile
from pathlib import Path

import pytest

from investigacao import cadastro_cnpj as cad
from investigacao import privacidade as p

NOMES = ("FULANA DE EXEMPLO", "BELTRANO DE EXEMPLO", "EMPRESA EXEMPLO LTDA")
DOCUMENTOS = ("***111222**", "11222333000181")
M14 = Path(__file__).resolve().parent.parent / "investigacao" / "resultados" / "m14_arquivos_do_cnpj.json"
SOCIO_ADMINISTRADOR, ADMINISTRADOR, DIRETOR = "49", "05", "10"


def linha(cnpj, tipo, nome="FULANA DE EXEMPLO", documento="***111222**", qualificacao=SOCIO_ADMINISTRADOR):
    celulas = [cnpj, tipo, nome, documento, qualificacao, "20200101", "", "***000000**", "", "00", "5"]
    return ";".join(f'"{c}"' for c in celulas) + "\r\n"


CSV = (linha("11222333", "2")
       + linha("44555666", "1", "EMPRESA EXEMPLO LTDA", "11222333000181") + linha("44555666", "2", "BELTRANO DE EXEMPLO")
       + linha("77888999", "2")
       + linha("55666777", "3") + linha("55666777", "3", "BELTRANO DE EXEMPLO")).encode("latin-1")
INTERESSE = {"11222333", "44555666", "55666777", "99000111"}
ESPERADO = {"11222333": (1, "2"), "44555666": (2, "misto"), "55666777": (2, "3")}


class _SoEscrita(io.RawIOBase):
    """Saída que não volta atrás: o zipfile grava o descritor de dados depois do arquivo."""

    def __init__(self):
        self.dados = bytearray()

    def writable(self):
        return True

    def write(self, b):
        self.dados += b
        return len(b)


def zip_com(*membros, fluxo=False, zip64=False, metodo=zipfile.ZIP_DEFLATED):
    if fluxo:
        saida = _SoEscrita()
        with zipfile.ZipFile(saida, "w", compression=metodo) as arquivo:
            for nome, conteudo in membros:
                with arquivo.open(nome, "w", force_zip64=zip64) as destino:
                    destino.write(conteudo)
        return bytes(saida.dados)
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", compression=metodo) as arquivo:
        for nome, conteudo in membros:
            arquivo.writestr(nome, conteudo)
    return saida.getvalue()


def em_blocos(dados: bytes, tamanho: int):
    return (dados[i:i + tamanho] for i in range(0, len(dados), tamanho))


@pytest.mark.parametrize("fluxo,zip64", [(False, False), (True, False), (True, True)])
@pytest.mark.parametrize("tamanho_do_bloco", [1, 7, 4096])
def test_conta_socios_por_cnpj_de_interesse(fluxo, zip64, tamanho_do_bloco):
    dados = zip_com(("K3241.K03200Y0.D51108.SOCIOCSV", CSV), fluxo=fluxo, zip64=zip64)
    contagem = cad.contar_socios(em_blocos(dados, tamanho_do_bloco), INTERESSE)
    assert contagem == ESPERADO


def test_resultado_nao_traz_nome_nem_documento():
    contagem = cad.contar_socios([zip_com(("s.csv", CSV))], INTERESSE)
    texto = repr(contagem)
    assert not any(nome in texto for nome in NOMES)
    assert not any(documento in texto for documento in DOCUMENTOS)
    assert all(len(valor) == 2 for valor in contagem.values())


def test_leitura_nao_abre_nem_grava_arquivo(monkeypatch, tmp_path):
    def proibido(*args, **kwargs):
        raise AssertionError("A leitura de sócios tentou abrir um arquivo")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("builtins.open", proibido)
    monkeypatch.setattr(io, "open", proibido)
    assert cad.contar_socios([zip_com(("s.csv", CSV))], INTERESSE) == ESPERADO
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("conteudo", [
    '"FULANA DE EXEMPLO";"2";"x";"***111222**";"49";"20200101";"";"";"";"00";"5"\r\n',
    '"11222333";"4";"FULANA DE EXEMPLO";"***111222**";"49";"20200101";"";"";"";"00";"5"\r\n',
    '"11222333";"2";"FULANA DE EXEMPLO";"***111222**"\r\n',
    '"1122233";"2";"FULANA DE EXEMPLO";"***111222**";"49";"20200101";"";"";"";"00";"5"\r\n',
    '"11222333";"2";"FULANA DE EXEMPLO";"***111222**";"S";"20200101";"";"";"";"00";"5"\r\n',
    '"11222333";"2";"FULANA DE EXEMPLO";"***111222**";"";"20200101";"";"";"";"00";"5"\r\n',
    '"11222333";"2";"FULANA DE EXEMPLO";"***111222**";"049";"20200101";"";"";"";"00";"5"\r\n',
])
def test_linha_fora_do_leiaute_para_sem_mostrar_o_conteudo(conteudo):
    dados = zip_com(("s.csv", (linha("11222333", "2") + conteudo).encode("latin-1")))
    with pytest.raises(cad.ArquivoInvalido) as erro:
        cad.contar_socios([dados], INTERESSE)
    mensagem = str(erro.value)
    assert "Linha 2" in mensagem
    assert "FULANA" not in mensagem and "111222" not in mensagem and erro.value.__cause__ is None


def test_linha_em_branco_e_ignorada():
    dados = zip_com(("s.csv", CSV + b"\r\n"))
    assert cad.contar_socios([dados], INTERESSE) == ESPERADO


def test_csv_ilegivel_vira_arquivo_invalido():
    # Campo maior que o limite do módulo csv (131.072 caracteres).
    dados = zip_com(("s.csv", linha("11222333", "2").encode() + b'"11222333";"2";"' + b"x" * 200_000 + b'"\r\n'))
    with pytest.raises(cad.ArquivoInvalido, match="Linha 2"):
        cad.contar_socios([dados], INTERESSE)


def _troca(dados: bytes, posicao: int, novo: bytes) -> bytes:
    return dados[:posicao] + novo + dados[posicao + len(novo):]


def test_crc_errado_e_recusado_e_nada_e_devolvido():
    dados = zip_com(("s.csv", CSV))
    crc = struct.unpack("<I", dados[14:18])[0]
    with pytest.raises(cad.ArquivoInvalido, match="CRC"):
        cad.contar_socios([_troca(dados, 14, struct.pack("<I", crc ^ 1))], INTERESSE)


def test_tamanho_declarado_diferente_e_recusado():
    dados = zip_com(("s.csv", CSV))
    with pytest.raises(cad.ArquivoInvalido, match="Tamanho"):
        cad.contar_socios([_troca(dados, 22, struct.pack("<I", len(CSV) - 1))], INTERESSE)


def test_zip_cortado_no_meio_e_recusado():
    dados = zip_com(("s.csv", CSV))
    with pytest.raises(cad.ArquivoInvalido, match="terminou"):
        cad.contar_socios([dados[:60]], INTERESSE)


def test_zip_com_dois_arquivos_e_recusado():
    dados = zip_com(("a.csv", CSV), ("b.csv", CSV))
    with pytest.raises(cad.ArquivoInvalido, match="mais de um"):
        cad.contar_socios([dados], INTERESSE)


def test_zip_sem_compressao_ou_cifrado_e_recusado():
    with pytest.raises(cad.ArquivoInvalido, match="Compressão 0"):
        cad.contar_socios([zip_com(("s.csv", CSV), metodo=zipfile.ZIP_STORED)], INTERESSE)
    dados = zip_com(("s.csv", CSV))
    bits = struct.unpack("<H", dados[6:8])[0]
    with pytest.raises(cad.ArquivoInvalido, match="cifrado"):
        cad.contar_socios([_troca(dados, 6, struct.pack("<H", bits | 1))], INTERESSE)


def test_dado_compactado_corrompido_e_recusado():
    dados = zip_com(("s.csv", CSV))
    inicio = 30 + len("s.csv")
    with pytest.raises(cad.ArquivoInvalido):
        cad.contar_socios([_troca(dados, inicio, b"\xff\xff\xff\xff")], INTERESSE)


def test_arquivo_que_nao_e_zip_e_recusado():
    with pytest.raises(cad.ArquivoInvalido, match="não começa"):
        cad.contar_socios([b"<html>login</html>" + b" " * 40], INTERESSE)


def test_limite_de_tamanho_descompactado():
    with pytest.raises(cad.ArquivoInvalido, match="passa de"):
        cad.contar_socios([zip_com(("s.csv", CSV))], INTERESSE, limite=100)


@pytest.mark.parametrize("interesse", [
    {"11222333000181"},
    {11222333},                    # inteiro nunca casaria com o texto lido do arquivo
    {"１１２２２３３３"},              # dígitos de largura cheia
    ["11222333"],                  # lista em vez de conjunto
])
def test_interesse_precisa_ser_conjunto_de_cnpj_basico_em_texto(interesse):
    with pytest.raises(ValueError):
        cad.contar_socios([zip_com(("s.csv", CSV))], interesse)


# --- Qualificação: só sócio e titular contam (decisão de 27/11/2026) ---

QUADROS = (
    # Limitada de um sócio pessoa física com administrador contratado.
    linha("11222333", "2") + linha("11222333", "2", "BELTRANO DE EXEMPLO", qualificacao=ADMINISTRADOR)
    # Só administrador e diretor, nenhum sócio.
    + linha("44555666", "2", qualificacao=ADMINISTRADOR) + linha("44555666", "1", qualificacao=DIRETOR)
    # Qualificação 77, que não está na tabela da Receita.
    + linha("55666777", "1", "EMPRESA EXEMPLO LTDA", qualificacao="22") + linha("55666777", "2", qualificacao="77")
    # Sócio pessoa jurídica (titular) e administrador pessoa física, com o código de um dígito.
    + linha("77888999", "1", "EMPRESA EXEMPLO LTDA", qualificacao="78") + linha("77888999", "2", qualificacao="5")
).encode("latin-1")


def test_administrador_e_diretor_nao_contam_como_socio():
    contagem = cad.contar_socios([zip_com(("s.csv", QUADROS))], {"11222333", "44555666", "55666777", "77888999"})
    assert contagem == {"11222333": (1, "2"), "44555666": (0, cad.SEM_SOCIO),
                        "55666777": (1, cad.TIPO_INDETERMINADO), "77888999": (1, "1")}


@pytest.mark.parametrize("cnpj,classe", [
    ("11222333", p.UMA_PESSOA),        # o administrador não esconde a limitada de um sócio só
    ("44555666", p.SEM_CONFIRMACAO),   # nenhum sócio
    ("55666777", p.SEM_CONFIRMACAO),   # qualificação fora da tabela mascara
    ("77888999", p.PESSOA_JURIDICA),   # único sócio é pessoa jurídica
])
def test_quadro_sem_administrador_decide_o_mascaramento(cnpj, classe):
    contagem = cad.contar_socios([zip_com(("s.csv", QUADROS))], {cnpj})
    cadastro = p.Cadastro(natureza="2062", socios=contagem[cnpj])
    assert p.classificar_fornecedor("11222333000181", "MERCADO EXEMPLO LTDA", cadastro=cadastro) == classe


def test_listas_de_qualificacao_batem_com_a_tabela_da_receita():
    """As constantes saem da tabela lida pela medição 14 em 27/11/2026."""
    qualificacoes = json.loads(M14.read_text(encoding="utf-8"))["qualificacoes"]
    tabela = {q["codigo"]: q["descricao"] for q in qualificacoes["tabela"]}
    assert set(tabela) == cad.QUALIFICACOES_CONHECIDAS and len(tabela) == qualificacoes["quantidade"] == 68
    assert {q["codigo"] for q in qualificacoes["de_socio"]} == cad.QUALIFICACOES_DE_SOCIO
    assert len(cad.QUALIFICACOES_DE_SOCIO) == 28 and cad.QUALIFICACOES_DE_SOCIO <= cad.QUALIFICACOES_CONHECIDAS
    assert all("Sócio" in tabela[c] or tabela[c].startswith("Titular") for c in cad.QUALIFICACOES_DE_SOCIO)
    # Administrador, diretor, procurador, beneficiário final e cotas em tesouraria não são sócio.
    for codigo in ("05", "10", "17", "49", "63", "69"):
        assert (codigo in cad.QUALIFICACOES_DE_SOCIO) == (codigo == "49"), (codigo, tabela[codigo])
    assert tabela[ADMINISTRADOR] == "Administrador" and tabela[SOCIO_ADMINISTRADOR] == "Sócio-Administrador"
    assert "77" not in tabela


def test_tipos_da_contagem_e_do_mascaramento_combinam():
    assert p.TIPOS_DE_QUADRO == cad.TIPOS_DE_SOCIO | {cad.TIPO_MISTO}
    assert cad.SEM_SOCIO not in p.TIPOS_DE_QUADRO and cad.TIPO_INDETERMINADO not in p.TIPOS_DE_QUADRO


# --- Arquivo vazio e campo extra ZIP64 ---

@pytest.mark.parametrize("conteudo", [b"", b"\r\n", b"\r\n\r\n"])
def test_arquivo_de_socios_sem_nenhuma_linha_e_recusado(conteudo):
    with pytest.raises(cad.ArquivoInvalido, match="sem nenhuma linha"):
        cad.contar_socios([zip_com(("s.csv", conteudo))], INTERESSE)


def _com_extra(dados: bytes, extra: bytes) -> bytes:
    """Troca o campo extra do cabeçalho local do primeiro arquivo do zip."""
    nome, antigo = struct.unpack("<HH", dados[26:30])
    return dados[:28] + struct.pack("<H", len(extra)) + dados[30:30 + nome] + extra + dados[30 + nome + antigo:]


def test_campo_extra_zip64_truncado_e_recusado():
    dados = _com_extra(zip_com(("s.csv", CSV)), b"\x01\x00\x10\x00\x00\x00")
    with pytest.raises(cad.ArquivoInvalido, match="truncado"):
        cad.contar_socios([dados], INTERESSE)


def test_zip64_sem_descritor_le_o_tamanho_do_campo_extra():
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", compression=zipfile.ZIP_DEFLATED) as arquivo:
        with arquivo.open("s.csv", "w", force_zip64=True) as destino:
            destino.write(CSV)
    dados = saida.getvalue()
    assert not struct.unpack("<H", dados[6:8])[0] & 0x8
    # Tamanhos de 32 bits marcados como "ver campo ZIP64", como num arquivo de mais de 4 GiB.
    dados = _troca(dados, 18, b"\xff" * 8)
    for bloco in (1, 4096):
        assert cad.contar_socios(em_blocos(dados, bloco), INTERESSE) == ESPERADO
    # O tamanho vem mesmo do campo extra: trocado, a conferência falha.
    posicao = 30 + len("s.csv") + 4
    with pytest.raises(cad.ArquivoInvalido, match="Tamanho"):
        cad.contar_socios([_troca(dados, posicao, struct.pack("<Q", len(CSV) + 1))], INTERESSE)
    with pytest.raises(cad.ArquivoInvalido, match="sem o tamanho"):
        cad.contar_socios([_com_extra(dados, b"")], INTERESSE)


def test_campo_zip64_vazio_basta_para_o_descritor_de_8_bytes():
    dados = zip_com(("s.csv", CSV), fluxo=True, zip64=True)
    outro_campo = b"\x55\x54\x05\x00" + b"\x01\x00\x00\x00\x00"
    assert cad.contar_socios([_com_extra(dados, outro_campo + b"\x01\x00\x00\x00")], INTERESSE) == ESPERADO
    # Sem o campo, o descritor seria lido com tamanhos de 4 bytes e a conferência falha.
    with pytest.raises(cad.ArquivoInvalido):
        cad.contar_socios([_com_extra(dados, outro_campo)], INTERESSE)


def test_cnpj_basico_sai_dos_14_digitos():
    assert cad.cnpj_basico("11.222.333/0001-81") == "11222333"
    assert cad.cnpj_basico("***.111.222-**") is None and cad.cnpj_basico(None) is None


def test_contagens_de_varios_arquivos_se_somam():
    total = {"11222333": (1, "2")}
    cad.juntar_contagens(total, {"11222333": (1, "1"), "44555666": (2, "2")})
    cad.juntar_contagens(total, {"44555666": (1, "2")})
    assert total == {"11222333": (2, "misto"), "44555666": (3, "2")}


def test_zero_socio_nao_muda_o_tipo_e_indeterminado_prevalece():
    total = {"11222333": (0, cad.SEM_SOCIO), "44555666": (1, "2"), "55666777": (2, "1")}
    cad.juntar_contagens(total, {"11222333": (1, "2"), "44555666": (0, cad.SEM_SOCIO),
                                 "55666777": (0, cad.TIPO_INDETERMINADO)})
    cad.juntar_contagens(total, {"55666777": (1, "1")})
    assert total == {"11222333": (1, "2"), "44555666": (1, "2"), "55666777": (3, cad.TIPO_INDETERMINADO)}


def test_pasta_de_destino_fica_fora_do_git():
    raiz = Path(__file__).resolve().parent.parent
    regras = (raiz / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert cad.PASTA_DESTINO == raiz / "dados" / "cnpj"
    assert "dados/cnpj/" in regras


# --- CNPJ alfanumérico (a Receita emite desde 31/07/2026) ---

def test_cnpj_basico_alfanumerico_mantem_as_letras():
    assert cad.cnpj_basico("12.ABC.345/01DE-35") == "12ABC345"
    assert cad.cnpj_basico("12.abc.345/01de-35") == "12ABC345"
    for invalido in ("12.ABC.345/01DE-36", "abc11222333000181", "11222333000182", "00.000.000/0000-00"):
        assert cad.cnpj_basico(invalido) is None


def test_socio_de_cnpj_alfanumerico_e_contado():
    dados = zip_com(("s.csv", CSV + linha("12ABC345", "2").encode("latin-1")))
    assert cad.contar_socios([dados], INTERESSE | {"12ABC345"}) == {**ESPERADO, "12ABC345": (1, "2")}


def test_cnpj_basico_em_minuscula_e_recusado_no_interesse_e_no_arquivo():
    with pytest.raises(ValueError):
        cad.contar_socios([zip_com(("s.csv", CSV))], {"12abc345"})
    with pytest.raises(cad.ArquivoInvalido, match="Linha 2"):
        cad.contar_socios([zip_com(("s.csv", (linha("11222333", "2") + linha("12abc345", "2")).encode("latin-1")))],
                          INTERESSE)


# --- Razão social do cadastro, só para quem a regra exibe (decisão de 28/11/2026) ---

EMPRESAS = ('"11222333";"  EXEMPLO COMERCIO S.A. ";"2054";"10";"1,00";"05";""\r\n'
            '"44555666";"FULANA DE EXEMPLO";"2135";"50";"1,00";"01";""\r\n'
            '"77888999";"";"2062";"49";"1,00";"01";""\r\n').encode("latin-1")


def test_razao_social_so_dos_cnpjs_pedidos():
    lidos = cad.razoes_sociais(em_blocos(zip_com(("e.csv", EMPRESAS)), 7), {"11222333", "77888999", "99999999"})
    assert lidos == {"11222333": "EXEMPLO COMERCIO S.A.", "77888999": ""}


def test_todas_as_razoes_sociais_de_um_repetido_para_quem_pede():
    empresas = EMPRESAS + EMPRESAS.replace(b"EXEMPLO COMERCIO S.A.", b"OUTRO NOME S.A.")
    repetidas = {}
    lidos = cad.razoes_sociais([zip_com(("e.csv", empresas))], {"11222333"}, repetidas=repetidas)
    assert (lidos, repetidas) == ({"11222333": "EXEMPLO COMERCIO S.A."}, {"11222333": {"OUTRO NOME S.A."}})


def test_razao_social_de_cnpj_pedido_repetido_para_sem_mostrar_o_conteudo():
    with pytest.raises(cad.ArquivoInvalido, match="Linha 2") as erro:
        cad.razoes_sociais([zip_com(("e.csv", EMPRESAS[:EMPRESAS.index(b"\r\n") + 2] * 2))], {"11222333"})
    assert "EXEMPLO" not in str(erro.value)
