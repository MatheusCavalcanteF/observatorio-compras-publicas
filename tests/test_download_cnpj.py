"""Testes do download dos arquivos do CNPJ. Sem rede: o transporte em fluxo é falso e os zips são fictícios."""
import hashlib
import io
import json
import struct
import zipfile
from collections import namedtuple

import pytest

from investigacao import arquivos_cnpj as arq
from investigacao import coleta

CATALOGO = {"intervalo": 1.0, "bloqueios": 3,
            "fontes": {"arquivos.exemplo.gov.br": {"nome": "Arquivos de teste", "teto": 20}}}
URL = "https://arquivos.exemplo.gov.br/dav/Empresas0.zip"
CSV = b'"11222333";"EMPRESA EXEMPLO LTDA";"2062";"49";"1000,00";"01";""\r\n' * 50


def zip_com(*membros, metodo=zipfile.ZIP_DEFLATED):
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", compression=metodo) as arquivo:
        for nome, conteudo in membros:
            arquivo.writestr(nome, conteudo)
    return saida.getvalue()


ZIP = zip_com(("K3241.K03200Y0.D61115.EMPRECSV", CSV))


def entrada(dados=ZIP, nome="Empresas0.zip", etag="abc123"):
    return {"nome": nome, "bytes": len(dados), "etag": etag, "modificado_em": "2026-11-16T10:01:04Z"}


class Falso:
    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.chamadas = 0
        self.esperas = []

    def transporte(self, url, cabecalhos, tempo_limite):
        self.chamadas += 1
        status, cabecalhos_resposta, blocos = self.respostas.pop(0)

        def gerar():
            for bloco in blocos:
                if isinstance(bloco, BaseException):
                    raise bloco
                yield bloco

        return status, cabecalhos_resposta, gerar(), lambda: None


def novo(tmp_path, respostas):
    falso = Falso(respostas)
    coletor = coleta.Coletor(catalogo=CATALOGO, pasta_cache=tmp_path / "cache", transporte=None,
                             dormir=falso.esperas.append, relogio=lambda: 0.0, transporte_em_fluxo=falso.transporte)
    return coletor, falso


def em_blocos(dados, tamanho=97):
    return [dados[i:i + tamanho] for i in range(0, len(dados), tamanho)]


def ok(dados=ZIP, etag='"abc123"'):
    return (200, {"Content-Length": str(len(dados)), "ETag": etag}, em_blocos(dados))


def pasta_vazia(pasta):
    return sorted(p.name for p in pasta.iterdir()) if pasta.exists() else []


def test_download_grava_com_o_nome_final_e_registra_o_manifesto(tmp_path):
    coletor, falso = novo(tmp_path, [ok()])
    destino = tmp_path / "cnpj"
    registro = arq.baixar_arquivo(coletor, URL, entrada(), destino)
    assert (destino / "Empresas0.zip").read_bytes() == ZIP
    assert pasta_vazia(destino) == ["Empresas0.zip"]
    assert registro["sha256"] == hashlib.sha256(ZIP).hexdigest()
    assert (registro["bytes"], registro["etag"], registro["bytes_descompactados"], registro["tentativas"]) == (
        len(ZIP), "abc123", len(CSV), 1)
    assert registro["modificado_em"] == "2026-11-16T10:01:04Z" and registro["baixado_em"]
    assert falso.chamadas == 1


def test_etag_fraco_ou_sem_aspas_e_aceito(tmp_path):
    coletor, _ = novo(tmp_path, [ok(etag='W/"abc123"'), ok(etag="abc123")])
    arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "a")
    arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "b")


def test_ja_baixado_exige_mesmo_tamanho_em_disco_e_mesmo_etag_no_manifesto(tmp_path):
    coletor, _ = novo(tmp_path, [ok()])
    pasta = tmp_path / "cnpj"
    registro = arq.baixar_arquivo(coletor, URL, entrada(), pasta)
    assert arq.ja_baixado(entrada(), registro, pasta)
    assert not arq.ja_baixado(entrada(etag="outro"), registro, pasta)
    assert not arq.ja_baixado(entrada(), None, pasta)
    assert not arq.ja_baixado(entrada(), {**registro, "sha256": None}, pasta)
    (pasta / "Empresas0.zip").write_bytes(ZIP[:-1])
    assert not arq.ja_baixado(entrada(), registro, pasta)


def test_arquivo_alterado_com_o_mesmo_tamanho_e_baixado_de_novo(tmp_path):
    coletor, falso = novo(tmp_path, [ok(), ok()])
    pasta = tmp_path / "cnpj"
    registro = arq.baixar_arquivo(coletor, URL, entrada(), pasta)
    alterado = bytearray(ZIP)
    alterado[40] ^= 0xFF
    (pasta / "Empresas0.zip").write_bytes(bytes(alterado))
    assert (pasta / "Empresas0.zip").stat().st_size == registro["bytes"]
    assert not arq.ja_baixado(entrada(), registro, pasta)
    novo_registro = arq.baixar_arquivo(coletor, URL, entrada(), pasta)
    assert (pasta / "Empresas0.zip").read_bytes() == ZIP and novo_registro["sha256"] == registro["sha256"]
    assert arq.ja_baixado(entrada(), novo_registro, pasta) and falso.chamadas == 2


@pytest.mark.parametrize("nome", [
    "../Empresas0.zip", "..\\Empresas0.zip", "sub/Empresas0.zip", "sub\\Empresas0.zip", "C:Empresas0.zip",
    "/tmp/Empresas0.zip", ".zip", ".Empresas0.zip", "Empresas0.zip.parcial", "Empresas0.exe", "CON.zip", "nul.zip",
    "Empresas 0.zip", "", None, "Empresas0.zip\n",
])
def test_nome_que_nao_e_arquivo_simples_e_recusado_sem_rede(tmp_path, nome):
    coletor, falso = novo(tmp_path, [ok()])
    with pytest.raises(arq.DownloadInvalido, match="Nome de arquivo fora do padrão"):
        arq.baixar_arquivo(coletor, URL, {**entrada(), "nome": nome}, tmp_path / "cnpj")
    with pytest.raises(arq.DownloadInvalido):
        arq.ja_baixado({**entrada(), "nome": nome}, {"etag": "abc123", "bytes": len(ZIP), "sha256": "x"}, tmp_path)
    assert falso.chamadas == 0
    assert sorted(p.name for p in tmp_path.rglob("*")) == []


def test_destino_seguro_fica_dentro_da_pasta(tmp_path):
    assert arq.destino_seguro(tmp_path, "Empresas0.zip") == tmp_path / "Empresas0.zip"
    assert arq.destino_seguro(tmp_path, "Simples.zip").parent == tmp_path


def test_resposta_maior_que_a_listagem_para_sem_deixar_arquivo(tmp_path):
    coletor, falso = novo(tmp_path, [(200, {}, em_blocos(ZIP + b"x" * 10))])
    with pytest.raises(arq.DownloadInvalido, match="passa dos"):
        arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "cnpj")
    assert pasta_vazia(tmp_path / "cnpj") == [] and falso.chamadas == 1


def test_resposta_cortada_tem_novas_tentativas_e_todas_contam(tmp_path):
    cortada = (200, {}, em_blocos(ZIP[:len(ZIP) // 2]))
    coletor, falso = novo(tmp_path, [cortada] * 5)
    with pytest.raises(arq.DownloadIncompleto):
        arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "cnpj")
    assert falso.chamadas == 5 and pasta_vazia(tmp_path / "cnpj") == []
    assert coletor.orcamento()["arquivos.exemplo.gov.br"]["requisicoes"] == 5


CAIU = (200, {}, em_blocos(ZIP[:100]) + [ConnectionResetError("caiu")])


@pytest.mark.parametrize("ler", [lambda coletor, pasta: arq.baixar_arquivo(coletor, URL, entrada(), pasta),
                                 lambda coletor, pasta: arq.ler_sem_gravar(coletor, URL, entrada(), _contar_linhas)[1]])
def test_a_espera_cresce_para_atravessar_uma_queda_de_minutos(tmp_path, ler):
    """Em 29/12/2026 a Receita cortou o mesmo arquivo três vezes em quatro minutos, e as pausas de 10 e 20 segundos não bastaram."""
    coletor, falso = novo(tmp_path, [CAIU] * 4 + [ok()])
    assert ler(coletor, tmp_path / "cnpj")["tentativas"] == 5
    assert [espera for espera in falso.esperas if espera >= 10] == [10, 30, 120, 300]


@pytest.mark.parametrize("status", [0, 500, 503])
@pytest.mark.parametrize("ler", [lambda coletor, pasta: arq.baixar_arquivo(coletor, URL, entrada(), pasta),
                                 lambda coletor, pasta: arq.ler_sem_gravar(coletor, URL, entrada(), _contar_linhas)[1]])
def test_receita_fora_do_ar_tambem_espera_e_tenta_de_novo(tmp_path, ler, status):
    coletor, falso = novo(tmp_path, [(status, {}, [])] * 3 + [ok()])  # as três são do cliente, com pausas curtas
    assert ler(coletor, tmp_path / "cnpj")["tentativas"] == 2 and falso.chamadas == 4


def test_receita_fora_do_ar_ate_o_fim_e_retomavel(tmp_path):
    coletor, falso = novo(tmp_path, [(503, {}, [])] * 15)
    with pytest.raises(arq.DownloadIncompleto, match="Empresas0.zip: a Receita respondeu 503"):
        arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "cnpj")
    assert falso.chamadas == 15 and pasta_vazia(tmp_path / "cnpj") == []


def test_queda_de_conexao_e_depois_sucesso(tmp_path):
    caiu = (200, {}, em_blocos(ZIP[:100]) + [ConnectionResetError("caiu")])
    coletor, falso = novo(tmp_path, [caiu, ok()])
    registro = arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "cnpj")
    assert registro["tentativas"] == 2 and falso.chamadas == 2
    assert pasta_vazia(tmp_path / "cnpj") == ["Empresas0.zip"]


def test_zip_cortado_no_fim_que_fecha_o_arquivo_tambem_e_incompleto(tmp_path):
    # Corta só o diretório central: o CRC confere, mas faltam bytes da listagem.
    coletor, falso = novo(tmp_path, [(200, {}, em_blocos(ZIP[:-10]))] * 5)
    with pytest.raises(arq.DownloadIncompleto):
        arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "cnpj")
    assert pasta_vazia(tmp_path / "cnpj") == []


def _troca(dados, posicao, novo):
    return dados[:posicao] + novo + dados[posicao + len(novo):]


def test_crc_errado_para_sem_nova_tentativa(tmp_path):
    crc = struct.unpack("<I", ZIP[14:18])[0]
    corrompido = _troca(ZIP, 14, struct.pack("<I", crc ^ 1))
    coletor, falso = novo(tmp_path, [ok(corrompido)])
    with pytest.raises(arq.DownloadInvalido, match="CRC"):
        arq.baixar_arquivo(coletor, URL, entrada(corrompido), tmp_path / "cnpj")
    assert falso.chamadas == 1 and pasta_vazia(tmp_path / "cnpj") == []


@pytest.mark.parametrize("dados,motivo", [
    (zip_com(("a.csv", CSV), ("b.csv", CSV)), "mais de um"),
    (zip_com(("a.csv", CSV), metodo=zipfile.ZIP_STORED), "Compressão 0"),
    (b"<html>login</html>" + b" " * 64, "não começa"),
])
def test_zip_fora_do_esperado_para(tmp_path, dados, motivo):
    coletor, _ = novo(tmp_path, [ok(dados)])
    with pytest.raises(arq.DownloadInvalido, match=motivo):
        arq.baixar_arquivo(coletor, URL, entrada(dados), tmp_path / "cnpj")
    assert pasta_vazia(tmp_path / "cnpj") == []


def test_diretorio_central_que_contradiz_o_cabecalho_local_para(tmp_path):
    # O cabeçalho local e o CRC conferem, mas o diretório central declara outro tamanho descompactado.
    dados = zip_com(("a.csv", CSV))
    central = dados.rindex(b"PK\x01\x02")
    tamanho_descompactado = struct.unpack("<I", dados[central + 24:central + 28])[0]
    alterado = dados[:central + 24] + struct.pack("<I", tamanho_descompactado + 1) + dados[central + 28:]
    coletor, _ = novo(tmp_path, [ok(alterado)])
    with pytest.raises(arq.DownloadInvalido, match="diretório central"):
        arq.baixar_arquivo(coletor, URL, entrada(alterado), tmp_path / "cnpj")
    assert pasta_vazia(tmp_path / "cnpj") == []


@pytest.mark.parametrize("cabecalhos,motivo", [
    ({"ETag": '"outro"'}, "mudou depois da listagem"),
    ({"Content-Length": "12"}, "Content-Length"),
])
def test_cabecalho_que_contradiz_a_listagem_para_antes_de_gravar(tmp_path, cabecalhos, motivo):
    coletor, falso = novo(tmp_path, [(200, cabecalhos, em_blocos(ZIP))])
    with pytest.raises(arq.DownloadInvalido, match=motivo):
        arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "cnpj")
    assert pasta_vazia(tmp_path / "cnpj") == [] and falso.chamadas == 1


def test_status_diferente_de_200_para(tmp_path):
    coletor, falso = novo(tmp_path, [(404, {}, [])])
    with pytest.raises(arq.DownloadInvalido, match="404") as erro:
        arq.baixar_arquivo(coletor, URL, entrada(), tmp_path / "cnpj")
    assert falso.chamadas == 1 and not isinstance(erro.value, arq.DownloadIncompleto)


def test_listagem_sem_etag_ou_tamanho_e_recusada_sem_rede(tmp_path):
    coletor, falso = novo(tmp_path, [])
    with pytest.raises(arq.DownloadInvalido, match="etag"):
        arq.baixar_arquivo(coletor, URL, {**entrada(), "etag": None}, tmp_path / "cnpj")
    assert falso.chamadas == 0


def test_parcial_antigo_e_descartado(tmp_path):
    pasta = tmp_path / "cnpj"
    pasta.mkdir()
    (pasta / "Empresas0.zip.parcial").write_bytes(b"lixo de outra tentativa")
    coletor, _ = novo(tmp_path, [ok()])
    arq.baixar_arquivo(coletor, URL, entrada(), pasta)
    assert pasta_vazia(pasta) == ["Empresas0.zip"]


Uso = namedtuple("Uso", "total used free")


def test_espaco_insuficiente_para_com_mensagem_clara(tmp_path):
    def pouco(_):
        return Uso(100 * arq.GIB, 98 * arq.GIB, 2 * arq.GIB)

    with pytest.raises(arq.EspacoInsuficiente, match=r"2\.00 GiB livres.*1\.50 GiB.*5\.00 GiB de folga"):
        arq.conferir_espaco(tmp_path, int(1.5 * arq.GIB), uso_do_disco=pouco)
    assert arq.conferir_espaco(tmp_path, int(1.5 * arq.GIB),
                               uso_do_disco=lambda _: Uso(100, 0, 7 * arq.GIB)) == 7 * arq.GIB


def _contar_linhas(blocos):
    from investigacao import cadastro_cnpj as cad
    return sum(1 for _ in cad.membro_unico(blocos))


def test_leitura_sem_gravar_nao_toca_o_disco_e_confere_o_tamanho(tmp_path, monkeypatch):
    coletor, falso = novo(tmp_path, [ok()])
    antes = sorted(p.name for p in tmp_path.rglob("*"))
    resultado, registro = arq.ler_sem_gravar(coletor, URL, entrada(), _contar_linhas)
    assert resultado >= 1 and registro["tentativas"] == 1 and registro["bytes"] == len(ZIP)
    # Só a conta do teto e o registro de chamadas mudam; nenhum arquivo de dados.
    depois = sorted(p.name for p in tmp_path.rglob("*"))
    assert set(depois) - set(antes) <= {"cache", "_orcamento", "arquivos.exemplo.gov.br.json", "_registro.jsonl"}


def test_leitura_sem_gravar_recomeca_o_leitor_depois_de_queda(tmp_path):
    caiu = (200, {}, em_blocos(ZIP[:100]) + [ConnectionResetError("caiu")])
    cortada = (200, {}, em_blocos(ZIP[:-5]))
    coletor, falso = novo(tmp_path, [caiu, cortada, ok()])
    chamadas = []

    def leitor(blocos):
        chamadas.append(1)
        return _contar_linhas(blocos)

    _, registro = arq.ler_sem_gravar(coletor, URL, entrada(), leitor)
    assert registro["tentativas"] == 3 and len(chamadas) == 3 and falso.chamadas == 3


def test_leitura_sem_gravar_com_erro_de_leiaute_para_sem_nova_tentativa(tmp_path):
    from investigacao import cadastro_cnpj as cad
    coletor, falso = novo(tmp_path, [ok()])

    def leitor(blocos):
        return cad.contar_socios(blocos, set())  # o CSV de teste tem 7 colunas, não 11

    with pytest.raises(arq.DownloadInvalido, match=r"Empresas0.zip: Linha 1 do arquivo de sócios fora do leiaute \(7 colunas\)"):
        arq.ler_sem_gravar(coletor, URL, entrada(), leitor)
    assert falso.chamadas == 1


def test_manifesto_ida_e_volta_sem_arquivo_provisorio(tmp_path):
    caminho = tmp_path / "cnpj" / "manifesto.json"
    assert arq.ler_manifesto(caminho) is None
    arq.gravar_manifesto(caminho, {"mes": "2026-11", "arquivos": {"Empresas0.zip": {"bytes": 1}}})
    assert arq.ler_manifesto(caminho) == {"mes": "2026-11", "arquivos": {"Empresas0.zip": {"bytes": 1}}}
    assert pasta_vazia(caminho.parent) == ["manifesto.json"]
    assert json.loads(caminho.read_text(encoding="utf-8"))["mes"] == "2026-11"
