"""Testes da leitura em fluxo do arquivo de sócios. Sem rede, com sócios fictícios.

Os nomes e documentos abaixo são inventados; o teste confere que nenhum deles sai da leitura.
"""
import io
import struct
import zipfile
from pathlib import Path

import pytest

from investigacao import cadastro_cnpj as cad

NOMES = ("FULANA DE EXEMPLO", "BELTRANO DE EXEMPLO", "EMPRESA EXEMPLO LTDA")
DOCUMENTOS = ("***111222**", "11222333000181")


def linha(cnpj, tipo, nome="FULANA DE EXEMPLO", documento="***111222**"):
    celulas = [cnpj, tipo, nome, documento, "49", "20200101", "", "***000000**", "", "00", "5"]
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


def test_interesse_precisa_ser_cnpj_basico():
    with pytest.raises(ValueError):
        cad.contar_socios([zip_com(("s.csv", CSV))], {"11222333000181"})


def test_cnpj_basico_sai_dos_14_digitos():
    assert cad.cnpj_basico("11.222.333/0001-81") == "11222333"
    assert cad.cnpj_basico("***.111.222-**") is None and cad.cnpj_basico(None) is None


def test_contagens_de_varios_arquivos_se_somam():
    total = {"11222333": (1, "2")}
    cad.juntar_contagens(total, {"11222333": (1, "1"), "44555666": (2, "2")})
    cad.juntar_contagens(total, {"44555666": (1, "2")})
    assert total == {"11222333": (2, "misto"), "44555666": (3, "2")}


def test_pasta_de_destino_fica_fora_do_git():
    raiz = Path(__file__).resolve().parent.parent
    regras = (raiz / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert cad.PASTA_DESTINO == raiz / "dados" / "cnpj"
    assert "dados/cnpj/" in regras
