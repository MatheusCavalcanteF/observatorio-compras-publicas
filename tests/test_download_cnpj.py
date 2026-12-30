"""Testes do download dos arquivos do CNPJ. Sem rede: o transporte em fluxo é falso e os zips são fictícios."""
import hashlib
import io
import json
import re
import struct
import zipfile
from collections import namedtuple

import pytest

from investigacao import arquivos_cnpj as arq
from investigacao import cadastro_cnpj as cad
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
        self.pedidos = []  # o Range de cada chamada
        self.esperas = []

    def transporte(self, url, cabecalhos, tempo_limite):
        self.chamadas += 1
        self.pedidos.append(cabecalhos.get("Range"))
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


FRACO = 'W/"abc123"'


@pytest.mark.parametrize("da_resposta,da_listagem", [(FRACO, FRACO), ('"abc123"', FRACO), (FRACO, "abc123"), ('"abc123"', "abc123")])
def test_arquivo_inteiro_aceita_o_mesmo_etag_forte_ou_fraco(tmp_path, da_resposta, da_listagem):
    """O arquivo que vem inteiro numa resposta só não emenda bytes: basta a etiqueta ser a mesma."""
    coletor, _ = novo(tmp_path, [ok(etag=da_resposta)])
    da_lista, pasta = entrada(etag=da_listagem), tmp_path / "cnpj"
    registro = arq.baixar_arquivo(coletor, URL, da_lista, pasta)
    assert registro["etag"] == da_listagem and arq.ja_baixado(da_lista, registro, pasta)


@pytest.mark.parametrize("da_resposta,da_listagem", [('W/"outro"', FRACO), ('"outro"', FRACO), ('W/"outro"', "abc123")])
def test_etag_fraco_de_outra_versao_e_recusado(tmp_path, da_resposta, da_listagem):
    coletor, falso = novo(tmp_path, [ok(etag=da_resposta)])
    with pytest.raises(arq.DownloadInvalido, match="mudou depois da listagem"):
        arq.baixar_arquivo(coletor, URL, entrada(etag=da_listagem), tmp_path / "cnpj")
    assert falso.chamadas == 1 and pasta_vazia(tmp_path / "cnpj") == []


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


# ---------- conexão que cai no meio: continuação por Range ----------

class Servidor:
    """A Receita de 29/12/2026: confirma o etag, aceita Range e derruba toda conexão depois de `limite` bytes.

    As chamadas de `fora_do_ar`, contadas do zero, recebem 503. Com `em_silencio`, a resposta cortada só termina, sem erro.
    """

    def __init__(self, dados=ZIP, limite=None, aceita_range=True, em_silencio=False, fora_do_ar=()):
        self.dados, self.limite, self.aceita_range = dados, limite, aceita_range
        self.em_silencio, self.fora_do_ar = em_silencio, fora_do_ar
        self.inicios = []  # o primeiro byte pedido em cada chamada
        self.esperas = []
        self.agora = 0.0

    def transporte(self, url, cabecalhos, tempo_limite):
        self.agora += 10
        inicio = int(re.fullmatch(r"bytes=(\d+)-", cabecalhos["Range"])[1]) if "Range" in cabecalhos else 0
        self.inicios.append(inicio)
        if len(self.inicios) - 1 in self.fora_do_ar:
            return 503, {}, iter(()), lambda: None
        total, primeiro = len(self.dados), inicio if self.aceita_range else 0
        resposta = {"Content-Length": str(total - primeiro), "ETag": '"abc123"'}
        if primeiro:
            resposta["Content-Range"] = f"bytes {primeiro}-{total - 1}/{total}"
        return 206 if primeiro else 200, resposta, self._corpo(primeiro), lambda: None

    def _corpo(self, primeiro):
        fim = len(self.dados) if self.limite is None else primeiro + self.limite
        yield from em_blocos(self.dados[primeiro:fim])
        if fim < len(self.dados) and not self.em_silencio:
            raise ConnectionResetError("caiu")

    def coletor(self, pasta_cache, teto=200):
        catalogo = {**CATALOGO, "fontes": {"arquivos.exemplo.gov.br": {"nome": "Arquivos de teste", "teto": teto}}}
        return coleta.Coletor(catalogo=catalogo, pasta_cache=pasta_cache, transporte=None, dormir=self.esperas.append,
                              relogio=lambda: 0.0, transporte_em_fluxo=self.transporte)

    @property
    def pausas(self):
        """As esperas entre as tentativas de um arquivo, sem o intervalo e as pausas de 3 e 6 segundos do cliente."""
        return [espera for espera in self.esperas if espera == 2 or espera >= 10]


def _baixar(coletor, pasta):
    return arq.baixar_arquivo(coletor, URL, entrada(), pasta)


def _ler_sem_gravar(coletor, pasta):
    return arq.ler_sem_gravar(coletor, URL, entrada(), _contar_linhas)[1]


DOS_DOIS_JEITOS = pytest.mark.parametrize("ler", [_baixar, _ler_sem_gravar], ids=["baixar", "sem-gravar"])
TERCO = len(ZIP) // 3 + 1
PARCIAL, MARCA = "Empresas0.zip.parcial", "Empresas0.zip.parcial.etag"
SO_DO_CLIENTE = {"_orcamento", "arquivos.exemplo.gov.br.json", "_registro.jsonl"}


@pytest.mark.parametrize("em_silencio", [False, True], ids=["com-erro", "em-silencio"])
def test_download_cortado_continua_do_byte_em_que_parou(tmp_path, em_silencio):
    servidor, pasta = Servidor(limite=TERCO, em_silencio=em_silencio), tmp_path / "cnpj"
    registro = _baixar(servidor.coletor(tmp_path / "cache"), pasta)
    assert servidor.inicios == [0, TERCO, 2 * TERCO] and servidor.pausas == [2, 2]
    assert (pasta / "Empresas0.zip").read_bytes() == ZIP and pasta_vazia(pasta) == ["Empresas0.zip"]
    inteiro = _baixar(Servidor().coletor(tmp_path / "outro"), tmp_path / "inteiro")
    assert registro.keys() == inteiro.keys() == {"nome", "bytes", "etag", "modificado_em", "sha256", "bytes_descompactados",
                                                 "baixado_em", "segundos", "tentativas"}
    assert (registro["sha256"], registro["bytes"], registro["bytes_descompactados"], registro["tentativas"]) == (
        hashlib.sha256(ZIP).hexdigest(), len(ZIP), len(CSV), 3)
    assert arq.ja_baixado(entrada(), registro, pasta)


@DOS_DOIS_JEITOS
def test_o_ponto_do_corte_nao_muda_o_resultado(tmp_path, ler):
    for limite in range(len(ZIP) // 25, len(ZIP) + 1, 11):
        servidor = Servidor(limite=limite)
        registro = ler(servidor.coletor(tmp_path / f"cache{limite}"), tmp_path / f"cnpj{limite}")
        assert registro["tentativas"] == len(servidor.inicios) == -(-len(ZIP) // limite)


def test_segundos_somam_os_pedacos_e_nao_a_tentativa_perdida(tmp_path):
    servidor = Servidor(limite=TERCO)  # cada chamada leva 10 segundos
    registro = arq.baixar_arquivo(servidor.coletor(tmp_path / "a"), URL, entrada(), tmp_path / "cnpj", lambda: servidor.agora)
    assert registro["segundos"] == 30.0
    servidor = Servidor(fora_do_ar=range(3))
    registro = arq.baixar_arquivo(servidor.coletor(tmp_path / "b"), URL, entrada(), tmp_path / "cnpj", lambda: servidor.agora)
    assert registro["segundos"] == 10.0 and len(servidor.inicios) == 4


def _parar_no_primeiro_pedaco(tmp_path, pasta):
    """Uma execução que gasta o teto depois do primeiro pedaço e deixa o `.parcial` para a seguinte."""
    with pytest.raises(coleta.TetoAtingido):
        _baixar(Servidor(limite=TERCO).coletor(tmp_path / "primeira", teto=1), pasta)


def test_execucao_seguinte_continua_o_parcial_da_anterior(tmp_path):
    pasta, servidor = tmp_path / "cnpj", Servidor()
    _parar_no_primeiro_pedaco(tmp_path, pasta)
    assert pasta_vazia(pasta) == [PARCIAL, MARCA] and (pasta / PARCIAL).read_bytes() == ZIP[:TERCO]
    assert json.loads((pasta / MARCA).read_text(encoding="utf-8")) == {"etag": "abc123", "bytes": len(ZIP)}
    registro = _baixar(servidor.coletor(tmp_path / "segunda"), pasta)
    assert servidor.inicios == [TERCO] and pasta_vazia(pasta) == ["Empresas0.zip"]
    assert registro["sha256"] == hashlib.sha256(ZIP).hexdigest() and (pasta / "Empresas0.zip").read_bytes() == ZIP


def test_receita_fora_do_ar_no_comeco_nao_apaga_o_parcial_da_execucao_anterior(tmp_path):
    pasta = tmp_path / "cnpj"
    _parar_no_primeiro_pedaco(tmp_path, pasta)
    fora = Servidor(fora_do_ar=range(100))
    with pytest.raises(arq.DownloadIncompleto, match="503"):
        _baixar(fora.coletor(tmp_path / "segunda"), pasta)
    assert fora.inicios == [TERCO] * 15 and (pasta / PARCIAL).read_bytes() == ZIP[:TERCO]
    volta = Servidor(fora_do_ar=range(3))
    assert _baixar(volta.coletor(tmp_path / "terceira"), pasta)["tentativas"] == 2
    assert volta.inicios == [TERCO] * 4 and (pasta / "Empresas0.zip").read_bytes() == ZIP


CERTA = json.dumps({"etag": "abc123", "bytes": len(ZIP)})


@pytest.mark.parametrize("parcial,marca", [
    (ZIP[:50], json.dumps({"etag": "outro", "bytes": len(ZIP)})), (ZIP[:50], json.dumps({"etag": "abc123", "bytes": len(ZIP) + 1})),
    (ZIP[:50], None), (ZIP[:50], "{"), (ZIP[:50], "[]"), (b"", CERTA), (ZIP, CERTA), (ZIP + b"x", CERTA), (None, CERTA),
], ids=["outro-etag", "outro-tamanho", "sem-marca", "marca-quebrada", "marca-de-outro-tipo", "vazio", "do-tamanho-final", "maior",
        "so-a-marca"])
def test_parcial_que_nao_e_da_mesma_versao_e_descartado(tmp_path, parcial, marca):
    pasta, servidor = tmp_path / "cnpj", Servidor()
    pasta.mkdir()
    if parcial is not None:
        (pasta / PARCIAL).write_bytes(parcial)
    if marca is not None:
        (pasta / MARCA).write_text(marca, encoding="utf-8")
    _baixar(servidor.coletor(tmp_path / "cache"), pasta)
    assert servidor.inicios == [0] and pasta_vazia(pasta) == ["Empresas0.zip"] and (pasta / "Empresas0.zip").read_bytes() == ZIP


def test_parcial_adulterado_nao_passa_na_conferencia_do_arquivo_inteiro(tmp_path):
    pasta = tmp_path / "cnpj"
    _parar_no_primeiro_pedaco(tmp_path, pasta)
    adulterado = bytearray(ZIP[:TERCO])
    adulterado[-1] ^= 0xFF
    (pasta / PARCIAL).write_bytes(bytes(adulterado))
    with pytest.raises(arq.DownloadInvalido) as erro:
        _baixar(Servidor().coletor(tmp_path / "segunda"), pasta)
    assert not isinstance(erro.value, arq.DownloadIncompleto) and pasta_vazia(pasta) == []


def test_zip_com_crc_errado_montado_em_pedacos_para(tmp_path):
    corrompido = _troca(ZIP, 14, struct.pack("<I", struct.unpack("<I", ZIP[14:18])[0] ^ 1))
    servidor = Servidor(corrompido, limite=TERCO)
    with pytest.raises(arq.DownloadInvalido, match="CRC"):
        arq.baixar_arquivo(servidor.coletor(tmp_path / "a"), URL, entrada(corrompido), tmp_path / "cnpj")
    assert servidor.inicios == [0, TERCO, 2 * TERCO] and pasta_vazia(tmp_path / "cnpj") == []
    servidor = Servidor(corrompido, limite=TERCO)
    with pytest.raises(arq.DownloadInvalido, match="CRC"):
        arq.ler_sem_gravar(servidor.coletor(tmp_path / "b"), URL, entrada(corrompido), _contar_linhas)
    assert servidor.inicios == [0, TERCO]  # o CRC está no segundo pedaço, e o erro já é do arquivo: o terceiro nem é pedido


# Os 100 primeiros bytes, com o etag da listagem, e a conexão cai.
COMECO = (200, {"Content-Length": str(len(ZIP)), "ETag": '"abc123"'}, em_blocos(ZIP[:100]) + [ConnectionResetError("caiu")])
ULTIMO, TOTAL = len(ZIP) - 1, len(ZIP)
DA_CONTINUACAO = {"Content-Length": str(TOTAL - 100), "Content-Range": f"bytes 100-{ULTIMO}/{TOTAL}", "ETag": '"abc123"'}


def continuacao(status=206, corpo=ZIP[100:], **trocas):
    """A resposta certa a partir do byte 100, com os cabeçalhos trocados ou, se None, tirados."""
    cabecalhos = {**DA_CONTINUACAO, **{nome.replace("_", "-"): valor for nome, valor in trocas.items()}}
    return status, {nome: valor for nome, valor in cabecalhos.items() if valor is not None}, em_blocos(corpo)


@DOS_DOIS_JEITOS
@pytest.mark.parametrize("resposta", [
    continuacao(), continuacao(Content_Length=None),
    continuacao(Content_Range=f" Bytes 100-{ULTIMO}/{TOTAL} "),
], ids=["completa", "sem-tamanho", "content-range-com-espaco"])
def test_continuacao_que_confere_e_aceita(tmp_path, ler, resposta):
    coletor, falso = novo(tmp_path, [COMECO, resposta])
    assert ler(coletor, tmp_path / "cnpj")["tentativas"] == 2 and falso.pedidos == [None, "bytes=100-"]


@DOS_DOIS_JEITOS
@pytest.mark.parametrize("resposta,motivo", [
    (continuacao(ETag=None), "sem etag"), (continuacao(ETag='"outro"'), "mudou depois da listagem"),
    (continuacao(ETag=FRACO), "etag fraco"),
    (continuacao(Content_Range=None), "Content-Range"), (continuacao(Content_Range=f"bytes 99-{ULTIMO}/{TOTAL}"), "Content-Range"),
    (continuacao(Content_Range=f"bytes 100-{ULTIMO - 1}/{TOTAL}"), "Content-Range"),
    (continuacao(Content_Range=f"bytes 100-{ULTIMO}/{TOTAL + 1}"), "Content-Range"),
    (continuacao(Content_Range=f"bytes 100-{ULTIMO}/*"), "Content-Range"),
    (continuacao(Content_Range=f"itens 100-{ULTIMO}/{TOTAL}"), "Content-Range"),
    (continuacao(Content_Length=str(TOTAL)), "Content-Length"), (continuacao(Content_Length="1"), "Content-Length"),
    (continuacao(Content_Length=None, corpo=ZIP[100:] + b"x"), "passa dos"),
    (continuacao(status=404), "404"), (continuacao(status=416, corpo=b""), "416"),
    ((200, {"ETag": '"outro"'}, em_blocos(ZIP)), "mudou depois da listagem"),
    ((200, {"Content-Length": str(TOTAL - 100)}, em_blocos(ZIP)), "Content-Length"),
], ids=["sem-etag", "outro-etag", "etag-fraco", "sem-trecho", "outro-comeco", "outro-fim", "outro-total", "total-aberto", "outra-unidade",
        "tamanho-do-arquivo", "outro-tamanho", "maior", "404", "416", "200-de-outra-versao", "200-de-outro-tamanho"])
def test_continuacao_que_contradiz_a_listagem_para_na_hora(tmp_path, ler, resposta, motivo):
    coletor, falso = novo(tmp_path, [COMECO, resposta])
    with pytest.raises(arq.DownloadInvalido, match=motivo) as erro:
        ler(coletor, tmp_path / "cnpj")
    assert not isinstance(erro.value, arq.DownloadIncompleto)
    assert falso.pedidos == [None, "bytes=100-"] and pasta_vazia(tmp_path / "cnpj") == []


@DOS_DOIS_JEITOS
def test_trecho_que_ninguem_pediu_e_recusado(tmp_path, ler):
    coletor, falso = novo(tmp_path, [(206, {"ETag": '"abc123"', "Content-Range": f"bytes 0-{ULTIMO}/{TOTAL}"}, em_blocos(ZIP))])
    with pytest.raises(arq.DownloadInvalido, match="206"):
        ler(coletor, tmp_path / "cnpj")
    assert falso.chamadas == 1 and pasta_vazia(tmp_path / "cnpj") == []


@DOS_DOIS_JEITOS
def test_bytes_sem_etag_nao_sao_emendados_com_outros(tmp_path, ler):
    """Sem o etag na primeira resposta, não há como saber de que versão são os bytes já lidos."""
    coletor, falso = novo(tmp_path, [CAIU, ok()])
    assert ler(coletor, tmp_path / "cnpj")["tentativas"] == 2 and falso.pedidos == [None, None]


COMECO_FRACO = (200, {**COMECO[1], "ETag": FRACO}, COMECO[2])


@pytest.mark.parametrize("da_listagem,comeco", [("abc123", COMECO_FRACO), (FRACO, COMECO_FRACO), (FRACO, COMECO)],
                         ids=["resposta-fraca", "tudo-fraco", "listagem-fraca"])
@pytest.mark.parametrize("ler", [lambda *a: arq.baixar_arquivo(*a[:3], a[3]), lambda *a: arq.ler_sem_gravar(*a[:3], _contar_linhas)[1]],
                         ids=["baixar", "sem-gravar"])
def test_bytes_de_etag_fraco_nao_sao_continuados(tmp_path, ler, da_listagem, comeco):
    """O etag fraco não garante os mesmos bytes: depois da queda, o pedido volta ao byte 0, sem Range."""
    coletor, falso = novo(tmp_path, [comeco, ok(etag=comeco[1]["ETag"])])
    assert ler(coletor, URL, entrada(etag=da_listagem), tmp_path / "cnpj")["tentativas"] == 2 and falso.pedidos == [None, None]


def test_parcial_de_etag_fraco_nao_e_aproveitado_nem_deixado(tmp_path):
    pasta, da_lista = tmp_path / "cnpj", entrada(etag=FRACO)
    pasta.mkdir()
    (pasta / PARCIAL).write_bytes(ZIP[:100])
    (pasta / MARCA).write_text(json.dumps({"etag": FRACO, "bytes": TOTAL}), encoding="utf-8")
    coletor, falso = novo(tmp_path, [COMECO_FRACO] * 5)
    with pytest.raises(coleta.FalhaDeRede):
        arq.baixar_arquivo(coletor, URL, da_lista, pasta)
    assert falso.pedidos == [None] * 5 and pasta_vazia(pasta) == []


def test_continuacao_de_listagem_com_etag_fraco_e_recusada():
    status, cabecalhos, _ = continuacao()
    resposta = coleta.RespostaEmFluxo(URL, status, {nome.lower(): valor for nome, valor in cabecalhos.items()}, "", iter(()))
    arq.conferir_cabecalhos(resposta, entrada(), 100)
    with pytest.raises(arq.DownloadInvalido, match="etag fraco"):
        arq.conferir_cabecalhos(resposta, entrada(etag=FRACO), 100)


FORTE_COM_W = '"W/abc123"'  # as aspas por fora: o etag é forte, e W/ faz parte do texto dele


@pytest.mark.parametrize("cabecalho,lido,fraco", [
    ('"abc123"', "abc123", False), ("abc123", "abc123", False), (FORTE_COM_W, "W/abc123", False), ('"w/abc123"', "w/abc123", False),
    (FRACO, FRACO, True), ('w/"abc123"', FRACO, True), (' W/"abc123" ', FRACO, True), ("W/abc123", FRACO, True),
    ('W/"W/abc123"', 'W/"W/abc123"', True), ('""', None, False), ('W/""', None, False), ("", None, False), (None, None, False)])
def test_etag_do_cabecalho_guarda_se_e_forte_ou_fraco(cabecalho, lido, fraco):
    assert arq.normalizar_etag(cabecalho) == lido and arq.etag_fraco(lido) is fraco


@pytest.mark.parametrize("ler", [lambda *a: arq.baixar_arquivo(*a[:3], a[3]), lambda *a: arq.ler_sem_gravar(*a[:3], _contar_linhas)[1]],
                         ids=["baixar", "sem-gravar"])
def test_etag_forte_que_comeca_por_w_e_continuado(tmp_path, ler):
    comeco = (200, {**COMECO[1], "ETag": FORTE_COM_W}, COMECO[2])
    coletor, falso = novo(tmp_path, [comeco, continuacao(ETag=FORTE_COM_W)])
    da_lista = entrada(etag=arq.normalizar_etag(FORTE_COM_W))
    assert ler(coletor, URL, da_lista, tmp_path / "cnpj")["tentativas"] == 2 and falso.pedidos == [None, "bytes=100-"]


def test_parcial_de_etag_forte_que_comeca_por_w_e_aproveitado(tmp_path):
    pasta, da_lista = tmp_path / "cnpj", entrada(etag="W/abc123")
    pasta.mkdir()
    (pasta / PARCIAL).write_bytes(ZIP[:100])
    (pasta / MARCA).write_text(json.dumps({"etag": "W/abc123", "bytes": TOTAL}), encoding="utf-8")
    coletor, falso = novo(tmp_path, [continuacao(ETag=FORTE_COM_W)])
    assert arq.baixar_arquivo(coletor, URL, da_lista, pasta)["tentativas"] == 1 and falso.pedidos == ["bytes=100-"]


@pytest.mark.parametrize("da_resposta,da_listagem", [
    (FORTE_COM_W, '"abc123"'), ('"abc123"', FORTE_COM_W), (FORTE_COM_W, FRACO), (FRACO, FORTE_COM_W)])
def test_etag_forte_que_comeca_por_w_nao_e_o_mesmo_sem_o_w(tmp_path, da_resposta, da_listagem):
    coletor, falso = novo(tmp_path, [ok(etag=da_resposta)])
    with pytest.raises(arq.DownloadInvalido, match="mudou depois da listagem"):
        arq.baixar_arquivo(coletor, URL, entrada(etag=arq.normalizar_etag(da_listagem)), tmp_path / "cnpj")
    assert falso.chamadas == 1 and pasta_vazia(tmp_path / "cnpj") == []


@DOS_DOIS_JEITOS
def test_arquivo_inteiro_sem_etag_no_lugar_da_continuacao_perde_a_confirmacao(tmp_path, ler):
    """O começo tinha o etag, mas o servidor ignorou o Range, mandou tudo de novo sem ele e caiu: esses bytes não se emendam."""
    coletor, falso = novo(tmp_path, [COMECO, CAIU, ok()])
    assert ler(coletor, tmp_path / "cnpj")["tentativas"] == 3 and falso.pedidos == [None, "bytes=100-", None]


@pytest.mark.parametrize("respostas,fica", [([COMECO], [PARCIAL, MARCA]), ([COMECO, CAIU], [])], ids=["com-etag", "refeito-sem-etag"])
def test_interrupcao_na_pausa_so_deixa_o_parcial_confirmado(tmp_path, respostas, fica):
    coletor, falso = novo(tmp_path, respostas)

    def dormir(segundos):
        if segundos >= 2 and falso.chamadas == len(respostas):
            raise KeyboardInterrupt
    coletor.dormir = dormir
    with pytest.raises(KeyboardInterrupt):
        _baixar(coletor, tmp_path / "cnpj")
    assert pasta_vazia(tmp_path / "cnpj") == fica


@DOS_DOIS_JEITOS
def test_queda_depois_do_ultimo_byte_nao_pede_mais_nada(tmp_path, ler):
    status, cabecalhos, blocos = ok()
    coletor, falso = novo(tmp_path, [(status, cabecalhos, [*blocos, ConnectionResetError("caiu")])])
    assert ler(coletor, tmp_path / "cnpj")["tentativas"] == 1 and falso.chamadas == 1


def test_servidor_que_ignora_o_range_e_manda_tudo_recomeca_o_parcial(tmp_path):
    coletor, falso = novo(tmp_path, [COMECO, ok()])
    registro = _baixar(coletor, tmp_path / "cnpj")
    assert falso.pedidos == [None, "bytes=100-"] and registro["tentativas"] == 2
    assert registro["sha256"] == hashlib.sha256(ZIP).hexdigest() and pasta_vazia(tmp_path / "cnpj") == ["Empresas0.zip"]
    # O mesmo com o parcial de uma execução anterior.
    pasta, servidor = tmp_path / "outra", Servidor(aceita_range=False)
    _parar_no_primeiro_pedaco(tmp_path, pasta)
    _baixar(servidor.coletor(tmp_path / "segunda"), pasta)
    assert servidor.inicios == [TERCO] and (pasta / "Empresas0.zip").read_bytes() == ZIP and pasta_vazia(pasta) == ["Empresas0.zip"]


@DOS_DOIS_JEITOS
def test_servidor_que_ignora_o_range_e_sempre_cai_gasta_as_tentativas(tmp_path, ler):
    """Ler de novo os mesmos bytes não é progresso: valem as pausas longas e o limite de antes."""
    servidor = Servidor(limite=TERCO, aceita_range=False)
    with pytest.raises((coleta.FalhaDeRede, arq.DownloadIncompleto)):
        ler(servidor.coletor(tmp_path / "cache"), tmp_path / "cnpj")
    assert len(servidor.inicios) == 6 and servidor.pausas == [2, 10, 30, 120, 300]


class ServidorInstavel(Servidor):
    """Ignora o Range só nas chamadas de `ignora`, contadas do zero, e corta cada chamada depois dos bytes de `limites` (o último se repete)."""

    def __init__(self, limites, ignora=()):
        super().__init__()
        self.limites, self.ignora = limites, ignora

    def transporte(self, *pedido):
        chamada = len(self.inicios)
        self.aceita_range, self.limite = chamada not in self.ignora, self.limites[min(chamada, len(self.limites) - 1)]
        return super().transporte(*pedido)


DECIMO = len(ZIP) // 10 + 1


@DOS_DOIS_JEITOS
def test_range_ignorado_uma_vez_nao_estraga_a_conta_do_progresso(tmp_path, ler):
    """A resposta inteira passou do ponto de antes e as seguintes continuam dela: cada queda é progresso, com a pausa curta."""
    servidor = ServidorInstavel([DECIMO, 2 * DECIMO, DECIMO], ignora={1})
    registro = ler(servidor.coletor(tmp_path / "cache"), tmp_path / "cnpj")
    assert servidor.inicios == [0, DECIMO, *(DECIMO * i for i in range(2, 10))]
    assert registro["tentativas"] == 10 and servidor.pausas == [2] * 9


@DOS_DOIS_JEITOS
def test_continuacao_aceita_depois_do_range_ignorado_e_progresso_mesmo_antes_do_ponto_perdido(tmp_path, ler):
    """O recomeço cai antes do ponto perdido, e isso não é progresso. As continuações dele são, embora ainda não o alcancem."""
    servidor = ServidorInstavel([8 * DECIMO, DECIMO], ignora={1})
    registro = ler(servidor.coletor(tmp_path / "cache"), tmp_path / "cnpj")
    assert servidor.inicios == [0, 8 * DECIMO, *(DECIMO * i for i in range(1, 10))]
    assert registro["tentativas"] == 11 and servidor.pausas == [2, 10] + [2] * 8


def test_parcial_de_outra_execucao_e_o_ponto_que_o_recomeco_precisa_passar(tmp_path):
    for limite, pausas in ((TERCO - 1, [10, 30, 120, 300]), (TERCO, [10, 30, 120, 300]), (TERCO + 1, [2, 10, 30, 120, 300])):
        pasta, servidor = tmp_path / str(limite) / "cnpj", Servidor(limite=limite, aceita_range=False)
        _parar_no_primeiro_pedaco(tmp_path / str(limite), pasta)
        with pytest.raises(coleta.FalhaDeRede):
            _baixar(servidor.coletor(tmp_path / str(limite) / "segunda"), pasta)
        assert servidor.pausas == pausas and servidor.inicios[0] == TERCO


@DOS_DOIS_JEITOS
def test_range_sempre_ignorado_com_corte_que_oscila_gasta_as_tentativas(tmp_path, ler):
    """Voltar ao ponto mais longe depois de um corte mais cedo não é progresso: sem isso, a conta zeraria a cada duas quedas."""
    servidor = ServidorInstavel([DECIMO * n for n in (3, 2, 3, 2, 3, 2, 3, 2, 3)], ignora=range(1000))
    with pytest.raises(coleta.FalhaDeRede):
        ler(servidor.coletor(tmp_path / "cache"), tmp_path / "cnpj")
    assert len(servidor.inicios) == 6 and servidor.pausas == [2, 10, 30, 120, 300]


@DOS_DOIS_JEITOS
def test_range_sempre_ignorado_com_corte_que_avanca_para_no_teto_de_quedas(tmp_path, ler):
    servidor = ServidorInstavel(range(50, 50 + 100), ignora=range(1000))
    with pytest.raises(arq.DownloadIncompleto, match="caiu 30 vezes"):
        ler(servidor.coletor(tmp_path / "cache"), tmp_path / "cnpj")
    assert len(servidor.inicios) == 30


@DOS_DOIS_JEITOS
def test_progresso_zera_a_conta_das_falhas(tmp_path, ler):
    """Sete pedaços com a Receita fora do ar entre um e outro: seis falhas, mais do que as cinco tentativas seguidas."""
    setimo = len(ZIP) // 7 + 1
    fora_do_ar = [chamada for chamada in range(25) if chamada % 4]  # três 503 depois de cada pedaço, uma falha para o arquivo
    servidor = Servidor(limite=setimo, fora_do_ar=fora_do_ar)
    registro = ler(servidor.coletor(tmp_path / "cache"), tmp_path / "cnpj")
    assert registro["tentativas"] == 7 + 6 and servidor.pausas == [2, 10] * 6
    assert sorted(set(servidor.inicios)) == [setimo * i for i in range(7)]


@DOS_DOIS_JEITOS
def test_falhas_seguidas_sem_progresso_param_com_as_pausas_de_sempre(tmp_path, ler):
    servidor, pasta = Servidor(limite=TERCO, fora_do_ar=range(1, 100)), tmp_path / "cnpj"
    with pytest.raises(arq.DownloadIncompleto, match="503"):
        ler(servidor.coletor(tmp_path / "cache"), pasta)
    assert servidor.pausas == [2, 10, 30, 120, 300] and servidor.inicios == [0] + [TERCO] * 15
    if ler is _baixar:  # o que já veio continua valendo para a próxima execução
        assert pasta_vazia(pasta) == [PARCIAL, MARCA] and (pasta / PARCIAL).read_bytes() == ZIP[:TERCO]


@DOS_DOIS_JEITOS
def test_um_byte_por_conexao_nao_prende_a_leitura(tmp_path, ler):
    servidor, pasta = Servidor(limite=1), tmp_path / "cnpj"
    with pytest.raises(arq.DownloadIncompleto, match=f"30 de {len(ZIP)} bytes"):
        ler(servidor.coletor(tmp_path / "cache"), pasta)
    assert servidor.inicios == list(range(30))
    if ler is _baixar:
        assert (pasta / PARCIAL).read_bytes() == ZIP[:30]


def _linha_de_socio(i):
    return f'"{i:08d}";"2";"SOCIO DE EXEMPLO {i * 7919}";"***{i * 7919 % 10**6:06d}**";"49";"20200101";"";"***000000**";"";"00";"4"\r\n'


ZIP_DE_SOCIOS = zip_com(("K3241.K03200Y0.D61115.SOCIOCSV", "".join(map(_linha_de_socio, range(300))).encode("latin-1")))


@pytest.mark.parametrize("em_silencio", [False, True], ids=["com-erro", "em-silencio"])
def test_socios_cortados_continuam_no_mesmo_leitor_sem_gravar_nada(tmp_path, em_silencio):
    quarto, chamadas = len(ZIP_DE_SOCIOS) // 4 + 1, []
    servidor = Servidor(ZIP_DE_SOCIOS, limite=quarto, em_silencio=em_silencio)

    def leitor(blocos):
        chamadas.append(1)
        perfil = cad.Perfil()
        return cad.contar_socios(blocos, {"00000007", "00000299"}, perfil=perfil), perfil.linhas

    resultado, registro = arq.ler_sem_gravar(servidor.coletor(tmp_path), URL, entrada(ZIP_DE_SOCIOS, "Socios0.zip"), leitor)
    assert resultado == ({"00000007": (1, "2"), "00000299": (1, "2")}, 300)
    assert len(chamadas) == 1 and registro["tentativas"] == 4 and registro["bytes"] == len(ZIP_DE_SOCIOS)
    assert servidor.inicios == [0, quarto, 2 * quarto, 3 * quarto] and servidor.pausas == [2, 2, 2]
    assert {p.name for p in tmp_path.rglob("*")} == SO_DO_CLIENTE


def test_socios_recomecam_quando_o_servidor_ignora_o_range(tmp_path):
    """O leitor volta ao começo com a resposta inteira que já chegou, sem gastar outro pedido."""
    coletor, falso = novo(tmp_path, [COMECO, ok()])
    chamadas = []

    def leitor(blocos):
        chamadas.append(1)
        return _contar_linhas(blocos)

    resultado, registro = arq.ler_sem_gravar(coletor, URL, entrada(), leitor)
    assert resultado >= 1 and registro["tentativas"] == 2 and len(chamadas) == 2
    assert falso.pedidos == [None, "bytes=100-"]
