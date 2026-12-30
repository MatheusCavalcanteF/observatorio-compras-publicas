"""Cadastro do CNPJ da fase 1: download, cruzamento, índice do mês e geração com nome de pessoa jurídica.

A Receita é falsa, os zips são montados aqui com nomes e documentos inventados, e qualquer conexão é recusada.
"""
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import socket
import zipfile
from collections import namedtuple
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import pyarrow.parquet as pq
import pytest

from investigacao import cadastro_cnpj as cad
from investigacao import coleta
from investigacao import m14_arquivos_do_cnpj as m14
from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from investigacao.arquivos_cnpj import DownloadInvalido, EspacoInsuficiente
from observatorio import acervo, cnpj, coletar, fornecedores, gerar, precos
from observatorio.retiradas import Retiradas
from tests import ficticio
from tests.ficticio import registro
from tests.test_observatorio_coletar import MATERIAIS, Fonte, _textos, _virar_byte, rodar

RAIZ = Path(__file__).resolve().parent.parent
MES = "2026-11"
NOME_DE_SOCIO = ficticio.NOMES_SECRETOS["socio"]
CPF_DE_SOCIO = "99988877766"
IDENTIFICADORES = (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, *ficticio.NATUREZA, "44555666", CPF_DE_SOCIO,
                   ficticio.DISTRIBUIDORA, ficticio.INDUSTRIA, ficticio.HOSTIL, "DISTRIBUIDORA", "INDUSTRIA")


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)
    # O cliente padrão conta o pedido no teto da investigação antes de abrir a conexão: aqui ele nem pode existir.
    monkeypatch.setattr(m15, "Coletor", lambda *_, **__: pytest.fail("usou o cliente e a conta da investigação"))


@pytest.fixture(autouse=True)
def disco_com_espaco(monkeypatch):
    """A folga de 5 GiB não pode depender da máquina que roda os testes."""
    uso = namedtuple("uso", "total used free")
    monkeypatch.setattr(cnpj.shutil, "disk_usage", lambda pasta: uso(10**12, 0, 10**12))


# ---------- arquivos da Receita, fictícios ----------

def zipado(linhas: list[tuple]) -> bytes:
    texto = "".join(";".join(f'"{celula}"' for celula in linha) + "\r\n" for linha in linhas)
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w", compression=zipfile.ZIP_DEFLATED) as arquivo:
        arquivo.writestr(zipfile.ZipInfo("K3241.CSV", (2026, 11, 16, 10, 0, 0)), texto.encode("latin-1"),
                         compress_type=zipfile.ZIP_DEFLATED)
    return saida.getvalue()


def empresa(basico: str, natureza: str, razao_social: str) -> tuple:
    return (basico, razao_social, natureza, "49", "1000,00", "01", "")


def socio(basico: str, tipo: str = "2", qualificacao: str = "49", numero: int = 0) -> tuple:
    """`numero` separa as pessoas: linhas com o mesmo número são da mesma."""
    return (basico, tipo, f"{NOME_DE_SOCIO} {'I' * numero}".strip(), CPF_DE_SOCIO, qualificacao, "20200101", "", CPF_DE_SOCIO, NOME_DE_SOCIO, "05", "4")


RAZOES = {**ficticio.RAZOES_SOCIAIS, "77888999": "FABRICA EXEMPLO S.A.",
          "66777888": f"66.777.888 {ficticio.NOMES_SECRETOS['mei']}", "11222333": ficticio.NOMES_SECRETOS["slu"]}


def arquivos_da_receita() -> dict[str, bytes]:
    """Os 22 arquivos que o cruzamento usa e um que ele ignora. Cada CNPJ fica no arquivo do seu primeiro algarismo."""
    arquivos = {}
    for i in range(10):
        de_exemplo = [basico for basico in ficticio.NATUREZA if basico[0] == str(i)]
        arquivos[f"Empresas{i}.zip"] = zipado([empresa(f"0{i}000000", "2054", "EMPRESA DE EXEMPLO S.A.")] + [
            empresa(basico, ficticio.NATUREZA[basico], RAZOES[basico]) for basico in de_exemplo])
        arquivos[f"Socios{i}.zip"] = zipado([socio(f"0{i}000000", qualificacao="10")] + [
            socio(basico, numero=n) for basico in de_exemplo for n in range(ficticio.SOCIOS.get(basico, [0])[0])]
            # administrador não é sócio: a limitada de um sócio continua de um sócio só
            + [socio(basico, qualificacao="05") for basico in de_exemplo if ficticio.NATUREZA[basico] != "2135"])
    arquivos["Simples.zip"] = zipado([("01000000", "N", "00000000", "00000000", "N", "00000000", "00000000")] + [
        (basico, "S", "20200101", "00000000", opcao, "20200101" if opcao == "S" else "00000000", "00000000")
        for basico, opcao in ficticio.OPCAO_MEI.items()])
    arquivos["Naturezas.zip"] = zipado([("2054", "Sociedade de exemplo"), ("2062", "Limitada de exemplo"), ("2135", "Individual")])
    arquivos["Cnaes.zip"] = zipado([("01", "Atividade de exemplo")])
    return arquivos


SOCIOS_ESPERADOS = {"22333444": [0, "nenhum"], "33444555": [2, "2"], "77888999": [0, "nenhum"], "66777888": None,
                    "11222333": [1, "2"], "88999000": [2, "2"], "44555666": None}


class Receita:
    """O compartilhamento de arquivos em memória: redirecionamento, listagem PROPFIND e download em blocos."""

    TOKEN = "Ab12Cd34Ef56Gh7"

    def __init__(self, arquivos: dict[str, bytes] | None = None, mes: str = MES):
        self.arquivos = arquivos_da_receita() if arquivos is None else arquivos
        self.pasta = m14.endereco_webdav(self.TOKEN, "/".join((*m14.CAMINHO_CNPJ, mes)))
        self.pedidos: list[str] = []
        self.falhas: dict[str, list[int]] = {}  # nome do arquivo ou "listagem": status, na ordem
        self.sem_etag: set[str] = set()
        self.corte: int | None = None  # bytes que cada conexão entrega antes de cair
        self.inicios: list[tuple[str, int]] = []  # o arquivo e o primeiro byte de cada download pedido

    def etag(self, nome: str) -> str:
        return hashlib.sha256(self.arquivos[nome]).hexdigest()[:32]

    def _listagem(self) -> bytes:
        caminho = urlsplit(self.pasta).path

        def resposta(nome, propriedades):
            return (f"<d:response><d:href>{caminho}{nome}</d:href><d:propstat><d:prop>{propriedades}</d:prop>"
                    "<d:status>HTTP/1.1 200 OK</d:status></d:propstat></d:response>")
        return ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                + resposta("", "<d:resourcetype><d:collection/></d:resourcetype>")
                + "".join(resposta(nome, f"<d:resourcetype/><d:getcontentlength>{len(dados)}</d:getcontentlength>"
                                         "<d:getlastmodified>Mon, 16 Nov 2026 10:01:04 GMT</d:getlastmodified>"
                                         + ("" if nome in self.sem_etag else f"<d:getetag>&quot;{self.etag(nome)}&quot;</d:getetag>"))
                          for nome, dados in self.arquivos.items()) + "</d:multistatus>").encode()

    def transporte(self, url, cabecalhos, tempo_limite, metodo="GET", corpo=None):
        if metodo == "PROPFIND":
            assert url == self.pasta
            self.pedidos.append("listagem")
            if self.falhas.get("listagem"):
                return self.falhas["listagem"].pop(0), {}, b""
            return 207, {}, self._listagem()
        self.pedidos.append("raiz")
        if url == m14.RAIZ_RECEITA:
            return 302, {"Location": f"{m14.RAIZ_RECEITA}index.php/s/{self.TOKEN}"}, b""
        return 200, {}, b"<html></html>"

    def em_fluxo(self, url, cabecalhos, tempo_limite):
        assert url.startswith(self.pasta)
        nome = url.removeprefix(self.pasta)
        self.pedidos.append(nome)
        inicio = int(cabecalhos["Range"].removeprefix("bytes=").removesuffix("-")) if "Range" in cabecalhos else 0
        self.inicios.append((nome, inicio))
        if self.falhas.get(nome):
            return self.falhas[nome].pop(0), {}, iter(()), lambda: None
        dados = self.arquivos[nome]
        trecho = {"Content-Range": f"bytes {inicio}-{len(dados) - 1}/{len(dados)}"} if inicio else {}
        return (206 if inicio else 200, {"Content-Length": str(len(dados) - inicio), "ETag": f'"{self.etag(nome)}"', **trecho},
                self._corpo(dados[inicio:]), lambda: None)

    def _corpo(self, dados: bytes):
        ate = len(dados) if self.corte is None else self.corte
        yield from (dados[i:min(i + 97, ate)] for i in range(0, min(len(dados), ate), 97))
        if ate < len(dados):
            raise ConnectionResetError("caiu")

    def cliente(self, pasta: Path, **opcoes):
        return cnpj.novo_coletor(pasta, transporte=self.transporte, transporte_em_fluxo=self.em_fluxo,
                                 dormir=lambda segundos: None, **opcoes)


BAIXADOS = [*(f"Empresas{i}.zip" for i in range(10)), "Naturezas.zip", "Simples.zip"]
DE_SOCIOS = [f"Socios{i}.zip" for i in range(10)]


@pytest.fixture
def receita() -> Receita:
    return Receita()


@pytest.fixture
def pasta(tmp_path, receita) -> Path:
    """A pasta do mês com Empresas, Simples e Naturezas já baixados."""
    destino = tmp_path / "cadastro" / MES
    cnpj.baixar(MES, destino, receita.cliente(destino))
    receita.pedidos.clear()
    return destino


def ler(caminho: Path) -> dict:
    return json.loads(caminho.read_text(encoding="utf-8"))


def gravar(caminho: Path, conteudo) -> None:
    caminho.write_text(json.dumps(conteudo, ensure_ascii=False), encoding="utf-8")


def indice(pasta: Path) -> dict:
    return ler(pasta / "indice_fornecedores.json")


def da_carga(registros=None) -> dict[int, dict]:
    return precos.juntar([ficticio.registros() if registros is None else registros])["registros"]


def basicos(registros=None) -> frozenset[str]:
    return frozenset(m16.interesse(m16.agrupar_fornecedores(da_carga(registros))))


def sem_identificador(texto: str) -> bool:
    return not [trecho for trecho in IDENTIFICADORES if trecho in texto.upper()]


def coletada(pasta: Path, registros=None, **pedido) -> Path:
    rodar(pasta, Fonte(registros), **(pedido or {"pdms": [500], "codigos": [200]}))
    return pasta


# ---------- baixar ----------

def test_baixar_traz_so_os_tres_grupos_e_guarda_o_sha256(tmp_path, receita):
    destino = tmp_path / "cadastro"
    resumo = cnpj.baixar(MES, destino, receita.cliente(destino))
    assert receita.pedidos == ["raiz", "raiz", "listagem", *BAIXADOS]
    assert (resumo["mes"], resumo["baixados"], resumo["ja_estavam"], resumo["requisicoes_a_receita"]) == (MES, 12, 0, 15)
    assert sorted(a.name for a in destino.iterdir()) == sorted([*BAIXADOS, "manifesto.json", "execucoes"])
    manifesto = ler(destino / "manifesto.json")
    assert manifesto["mes"] == MES and len(manifesto["listagem"]) == 23
    for nome in BAIXADOS:
        assert (destino / nome).read_bytes() == receita.arquivos[nome]
        assert manifesto["arquivos"][nome]["sha256"] == hashlib.sha256(receita.arquivos[nome]).hexdigest()
        assert manifesto["arquivos"][nome]["etag"] == receita.etag(nome)


def test_baixar_de_novo_so_lista_e_pula_o_que_ja_esta_conferido(pasta, receita):
    antes = {a.name: a.stat().st_mtime_ns for a in pasta.glob("*.zip")}
    resumo = cnpj.baixar(MES, pasta, receita.cliente(pasta))
    assert receita.pedidos == ["raiz", "raiz", "listagem"] and (resumo["baixados"], resumo["ja_estavam"]) == (0, 12)
    assert {a.name: a.stat().st_mtime_ns for a in pasta.glob("*.zip")} == antes


def test_baixar_aproveita_o_manifesto_da_medicao_15(pasta, receita):
    manifesto = ler(pasta / "manifesto.json")
    execucoes = [{"quando": "2026-11-28T03:37:17Z", "requisicoes_a_receita": 13}]
    gravar(pasta / "manifesto.json", {**manifesto, "execucoes": execucoes})
    assert cnpj.baixar(MES, pasta, receita.cliente(pasta))["baixados"] == 0
    assert ler(pasta / "manifesto.json")["execucoes"] == execucoes  # a conta da investigação não ganha pedidos daqui


def test_baixar_interrompido_retoma_do_arquivo_que_faltou(tmp_path, receita):
    destino = tmp_path / "cadastro"
    receita.falhas["Empresas4.zip"] = [404]
    with pytest.raises(DownloadInvalido, match="Empresas4.zip"):
        cnpj.baixar(MES, destino, receita.cliente(destino))
    assert list(ler(destino / "manifesto.json")["arquivos"]) == BAIXADOS[:4] and not list(destino.glob("*.parcial"))
    receita.pedidos.clear()
    assert cnpj.baixar(MES, destino, receita.cliente(destino))["ja_estavam"] == 4
    assert receita.pedidos[3:] == BAIXADOS[4:]


def test_receita_que_corta_toda_conexao_da_o_mesmo_cadastro(tmp_path, pasta, receita):
    """Em 29/12/2026 ela cortou o mesmo arquivo em cerca de 53,5 MB, 15 vezes seguidas."""
    receita.corte, receita.inicios, destino = 150, [], tmp_path / "cortado"
    assert cnpj.baixar(MES, destino, receita.cliente(destino))["baixados"] == 12
    assert len(receita.inicios) > 12 and {inicio % 150 for _, inicio in receita.inicios} == {0}
    assert sorted(a.name for a in destino.iterdir()) == sorted([*BAIXADOS, "manifesto.json", "execucoes"])
    esperado, feito = ler(pasta / "manifesto.json")["arquivos"], ler(destino / "manifesto.json")["arquivos"]
    assert {nome: (r["sha256"], r["etag"], r["bytes_descompactados"]) for nome, r in feito.items()} == {
        nome: (r["sha256"], r["etag"], r["bytes_descompactados"]) for nome, r in esperado.items()}
    receita.inicios.clear()
    cnpj.atualizar_socios(destino, basicos(), receita.cliente(destino))
    assert len(receita.inicios) > 10 and indice(destino)["socios"] == SOCIOS_ESPERADOS
    assert not [a for a in destino.rglob("*") if a.name.startswith("Socios") or ".parcial" in a.name]


def test_teto_no_meio_de_um_arquivo_deixa_o_parcial_para_a_execucao_seguinte(tmp_path, receita):
    destino, receita.corte = tmp_path / "cadastro", 150
    with pytest.raises(coleta.TetoAtingido):
        cnpj.baixar(MES, destino, receita.cliente(destino, teto=4))  # três da listagem e o primeiro pedaço
    assert sorted(a.name for a in destino.iterdir()) == ["Empresas0.zip.parcial", "Empresas0.zip.parcial.etag", "execucoes",
                                                         "manifesto.json"]
    receita.inicios.clear()
    assert cnpj.baixar(MES, destino, receita.cliente(destino))["baixados"] == 12
    assert receita.inicios[0] == ("Empresas0.zip", 150) and not list(destino.glob("*.parcial*"))


def test_arquivo_adulterado_em_disco_e_baixado_de_novo(pasta, receita):
    _virar_ultimo_byte(pasta / "Empresas2.zip")
    assert cnpj.baixar(MES, pasta, receita.cliente(pasta))["baixados"] == 1
    assert receita.pedidos[3:] == ["Empresas2.zip"] and (pasta / "Empresas2.zip").read_bytes() == receita.arquivos["Empresas2.zip"]


def _virar_ultimo_byte(caminho: Path) -> None:
    dados = bytearray(caminho.read_bytes())
    dados[-1] ^= 1  # comentário do zip: o conteúdo continua legível, e só o SHA-256 denuncia
    caminho.write_bytes(bytes(dados))


@pytest.mark.parametrize("estragar,trecho", [
    (lambda r: r.arquivos.pop("Empresas9.zip"), "9 arquivos de Empresas"),
    (lambda r: r.arquivos.update({"Empresas10.zip": b"x"}), "11 arquivos de Empresas"),
    (lambda r: r.arquivos.pop("Simples.zip"), "0 arquivos de Simples"),
    (lambda r: r.arquivos.pop("Socios3.zip"), "9 arquivos de Socios"),
    (lambda r: r.sem_etag.add("Empresas3.zip"), "etag"),
    (lambda r: r.arquivos.update({"Simples.zip": b""}), "tamanho"),
])
def test_listagem_fora_do_esperado_para_antes_de_baixar(tmp_path, receita, estragar, trecho):
    estragar(receita)
    with pytest.raises(m14.ListagemInvalida, match=trecho):
        cnpj.baixar(MES, tmp_path / "c", receita.cliente(tmp_path / "c"))
    assert receita.pedidos == ["raiz", "raiz", "listagem"] and not list((tmp_path / "c").glob("*.zip"))


def test_sem_espaco_em_disco_nao_baixa_nada(tmp_path, receita, monkeypatch):
    uso = namedtuple("uso", "total used free")
    monkeypatch.setattr(cnpj.shutil, "disk_usage", lambda pasta: uso(10**12, 10**12, 10**9))
    with pytest.raises(EspacoInsuficiente):
        cnpj.baixar(MES, tmp_path / "c", receita.cliente(tmp_path / "c"))
    assert receita.pedidos == ["raiz", "raiz", "listagem"] and not list((tmp_path / "c").glob("*.zip"))


def test_bloqueio_da_fonte_para_e_so_volta_com_ordem_explicita(tmp_path, receita):
    destino = tmp_path / "cadastro"
    receita.falhas["Empresas1.zip"] = [403, 403, 403]
    with pytest.raises(coleta.FonteBloqueada):
        cnpj.baixar(MES, destino, receita.cliente(destino))
    with pytest.raises(coleta.FonteBloqueada, match="depois-de-bloqueio"):
        receita.cliente(destino)
    receita.pedidos.clear()
    assert cnpj.baixar(MES, destino, receita.cliente(destino, depois_de_bloqueio=True))["baixados"] == 11
    assert "Empresas0.zip" not in receita.pedidos


@pytest.mark.parametrize("mes", ["2026-13", "2026-1", "novembro", "../2026-11", ""])
def test_mes_fora_do_formato_e_recusado_sem_rede(tmp_path, receita, mes):
    with pytest.raises(coletar.PedidoInvalido, match="AAAA-MM"):
        cnpj.baixar(mes, tmp_path / "c", receita.cliente(tmp_path / "c"))
    assert receita.pedidos == []


def test_pasta_de_outro_mes_nao_e_reaproveitada(pasta, receita):
    with pytest.raises(coletar.PedidoInvalido, match="outro mês"):
        cnpj.baixar("2026-12", pasta, receita.cliente(pasta))
    assert receita.pedidos == []


def test_cliente_tem_o_teto_da_receita_e_conta_na_propria_pasta(tmp_path, receita):
    conta_da_investigacao = coleta.PASTA_CACHE / "_orcamento" / f"{m14.DOMINIO}.json"
    antes = conta_da_investigacao.read_bytes() if conta_da_investigacao.is_file() else None
    destino = tmp_path / "cadastro"
    for numero in ("0001", "0002"):
        cliente = receita.cliente(destino)
        assert cliente.catalogo["fontes"][m14.DOMINIO]["teto"] == 60 and cliente.pasta == destino / "execucoes" / numero
        cnpj.baixar(MES, destino, cliente)
    contas = [ler(destino / "execucoes" / n / "_orcamento" / f"{m14.DOMINIO}.json")["requisicoes"] for n in ("0001", "0002")]
    assert contas == [15, 3] and not list(destino.rglob("*.corpo"))
    assert (conta_da_investigacao.read_bytes() if conta_da_investigacao.is_file() else None) == antes


def test_teto_da_receita_interrompe_a_execucao(tmp_path, receita):
    destino = tmp_path / "cadastro"
    cliente = receita.cliente(destino)
    cliente.catalogo["fontes"][m14.DOMINIO]["teto"] = 5
    with pytest.raises(coleta.TetoAtingido):
        cnpj.baixar(MES, destino, cliente)
    assert len(receita.pedidos) == 5


# ---------- pasta ----------

@pytest.mark.parametrize("onde", ["docs", "docs/2026-11", "dados", "dados/cnpj", "dados/cache", "dados/cache/2026-11",
                                  "dados/coleta_fase1", "observatorio", "tests/cadastro", "."])
def test_pasta_dentro_do_repositorio_so_em_dados_cnpj(onde):
    existia = (RAIZ / onde).exists()
    for tentar in (lambda: cnpj.novo_coletor(RAIZ / onde), lambda: cnpj.baixar(MES, RAIZ / onde, object()),
                   lambda: cnpj.cruzar(RAIZ / onde, basicos()), lambda: cnpj.atualizar_socios(RAIZ / onde, basicos()),
                   lambda: cnpj.carregar_cadastro(RAIZ / onde, da_carga())):
        with pytest.raises(coletar.PedidoInvalido, match="dados/cnpj"):
            tentar()
    assert (RAIZ / onde).exists() is existia


def test_pasta_padrao_e_a_do_mes_e_fica_fora_do_git():
    assert cnpj.pasta_do_mes(MES) == RAIZ / "dados" / "cnpj" / MES == cnpj.conferir_pasta(RAIZ / "dados" / "cnpj" / MES)
    assert "dados/cnpj/" in (RAIZ / ".gitignore").read_text(encoding="utf-8").splitlines()


# ---------- cruzar e atualizar-socios ----------

def test_cruzar_sem_os_socios_guarda_o_que_leu_e_diz_o_comando(pasta, receita):
    with pytest.raises(fornecedores.CruzamentoIncompleto) as parada:
        cnpj.cruzar(pasta, basicos(), coleta=Path("dados/minha coleta"))
    mensagem = str(parada.value)
    assert "7 de 7 CNPJs básicos" in mensagem and sem_identificador(mensagem)
    assert f'python -m observatorio.cnpj atualizar-socios --mes 2026-11 --pasta {pasta.as_posix()} --coleta "dados/minha coleta"' in mensagem
    feito = indice(pasta)
    assert feito["natureza"] == {**ficticio.NATUREZA, "44555666": None} and feito["socios"] == {}  # None: procurado e ausente
    assert feito["opcao_mei"] == {**dict.fromkeys(basicos()), **ficticio.OPCAO_MEI}
    assert receita.pedidos == []


def test_atualizar_socios_conta_e_completa_o_indice(pasta, receita):
    resumo = cnpj.atualizar_socios(pasta, basicos(), receita.cliente(pasta))
    assert receita.pedidos == DE_SOCIOS and resumo["requisicoes_a_receita"] == 10
    feito = indice(pasta)
    assert set(feito) == {"mes", "arquivos_sha256", "basicos_repetidos_em_empresas", "natureza", "opcao_mei", "socios"}
    assert feito["socios"] == SOCIOS_ESPERADOS and feito["mes"] == MES and feito["basicos_repetidos_em_empresas"] == []
    assert feito["arquivos_sha256"] == {nome: hashlib.sha256(receita.arquivos[nome]).hexdigest() for nome in BAIXADOS
                                        if nome != "Naturezas.zip"}
    assert (resumo["cnpjs_basicos"], resumo["em_empresas"], resumo["no_simples"], resumo["com_quadro_de_socios"]) == (7, 6, 2, 5)
    assert cnpj.cruzar(pasta, basicos())["socios_que_faltavam"] == 0


class ReceitaSemContinuacao(Receita):
    """A primeira conexão de cada arquivo de sócios cai no fim do zip, e a continuação volta com o arquivo inteiro."""

    def em_fluxo(self, url, cabecalhos, tempo_limite):
        nome = url.removeprefix(self.pasta)
        cai = nome.startswith("Socios") and "Range" not in cabecalhos
        status, resposta, _, fechar = super().em_fluxo(url, {}, tempo_limite)

        def corpo():
            yield self.arquivos[nome][:-10] if cai else self.arquivos[nome]
            if cai:
                raise ConnectionResetError("caiu")
        return status, resposta, corpo(), fechar


@pytest.mark.parametrize("tipo_de_receita", [Receita, ReceitaSemContinuacao], ids=["de-uma-vez", "com-recomeco"])
def test_socio_repetido_em_outro_arquivo_deixa_a_limitada_sem_nome(tmp_path, tipo_de_receita):
    receita, destino = tipo_de_receita(), tmp_path / "cadastro" / MES
    receita.arquivos["Socios5.zip"] = zipado([socio("11222333", qualificacao="22"), socio("33444555", qualificacao="22")])
    cnpj.baixar(MES, destino, receita.cliente(destino))
    cnpj.atualizar_socios(destino, basicos(), receita.cliente(destino))
    quadros = indice(destino)["socios"]
    assert quadros == SOCIOS_ESPERADOS and quadros["11222333"] == [1, "2"]
    publico = p.fornecedor_publico(ficticio.cnpj("112223330001"), "MERCADO EXEMPLO LTDA",
                                   cadastro=p.Cadastro(natureza="2062", socios=tuple(quadros["11222333"])))
    assert publico == {"classe": "CNPJ de uma pessoa", "documento": None, "nome": None}


def test_nada_de_socio_fica_em_disco(pasta, receita):
    cnpj.atualizar_socios(pasta, basicos(), receita.cliente(pasta))
    arquivos = [a for a in pasta.rglob("*") if a.is_file()]
    assert not [a for a in arquivos if a.name.startswith("Socios") or a.suffix in (".parcial", ".tmp")]
    for arquivo in arquivos:
        conteudo = arquivo.read_bytes()
        if arquivo.suffix == ".zip":
            with zipfile.ZipFile(io.BytesIO(conteudo)) as aberto:
                conteudo = b"".join(aberto.read(nome) for nome in aberto.namelist())
        for segredo in (NOME_DE_SOCIO, "INVISIVEL", CPF_DE_SOCIO):
            assert segredo.encode() not in conteudo, arquivo.name
    texto = (pasta / "indice_fornecedores.json").read_text(encoding="utf-8")
    assert not [palavra for palavra in (*ficticio.PALAVRAS_SECRETAS, "EXEMPLO", "LTDA", "S.A.") if palavra in texto]


def _anotar_interesses(monkeypatch) -> list:
    pedidos, original = [], m15.contar_socios

    def contar(blocos, interesse, **opcoes):
        pedidos.append(interesse)
        return original(blocos, interesse, **opcoes)
    monkeypatch.setattr(m15, "contar_socios", contar)
    return pedidos


def test_cnpj_novo_se_soma_ao_indice_sem_refazer_os_cobertos(pasta, receita, monkeypatch):
    interesses = _anotar_interesses(monkeypatch)
    cnpj.atualizar_socios(pasta, frozenset({"33444555", "11222333"}), receita.cliente(pasta))
    primeiro = indice(pasta)
    resumo = cnpj.atualizar_socios(pasta, frozenset({"33444555", "22333444"}), receita.cliente(pasta))
    assert set(interesses) == {frozenset({"33444555", "11222333"}), frozenset({"22333444"})}
    assert (resumo["ja_no_indice"], resumo["lidos_dos_arquivos"], resumo["socios_que_faltavam"]) == (1, 1, 1)
    for campo in ("natureza", "opcao_mei", "socios"):  # quem saiu da carga continua valendo para a próxima
        assert primeiro[campo].items() <= indice(pasta)[campo].items() and len(indice(pasta)[campo]) == 3


def test_tudo_coberto_nao_faz_requisicao_nem_abre_cliente(pasta, receita, monkeypatch):
    cnpj.atualizar_socios(pasta, basicos(), receita.cliente(pasta))
    receita.pedidos.clear()
    execucoes = sorted((pasta / "execucoes").iterdir())
    monkeypatch.setattr(cnpj, "novo_coletor", lambda *a, **k: pytest.fail("abriu o cliente da Receita"))
    monkeypatch.setattr(m15, "ler_empresas", lambda *a, **k: pytest.fail("releu Empresas"))
    assert cnpj.atualizar_socios(pasta, basicos())["requisicoes_a_receita"] == 0
    assert receita.pedidos == [] and sorted((pasta / "execucoes").iterdir()) == execucoes


def test_falha_no_meio_dos_socios_guarda_o_cadastro_e_nao_a_contagem(pasta, receita):
    receita.falhas["Socios6.zip"] = [404]
    with pytest.raises(DownloadInvalido, match="Socios6.zip"):
        cnpj.atualizar_socios(pasta, basicos(), receita.cliente(pasta))
    assert indice(pasta)["socios"] == {} and len(indice(pasta)["natureza"]) == 7
    assert cnpj.atualizar_socios(pasta, basicos(), receita.cliente(pasta))["lidos_dos_arquivos"] == 0
    assert indice(pasta)["socios"] == SOCIOS_ESPERADOS


def _com_empresas(receita: Receita, nome: str, linhas: list[tuple]) -> None:
    receita.arquivos[nome] = zipado(linhas)


def test_cnpj_repetido_em_empresas_fica_marcado_e_sai_mascarado(tmp_path, receita):
    _com_empresas(receita, "Empresas2.zip", [empresa("22333444", "2054", "INDUSTRIA EXEMPLO S.A."), empresa("09000000", "2054", "X"),
                                             empresa("09000000", "2054", "X")])
    _com_empresas(receita, "Empresas3.zip", [empresa("33444555", "2062", "DISTRIBUIDORA MODELO LTDA"),
                                             empresa("22333444", "2135", "OUTRA DE EXEMPLO")])
    destino = tmp_path / "cadastro"
    cnpj.baixar(MES, destino, receita.cliente(destino))
    cnpj.atualizar_socios(destino, basicos(), receita.cliente(destino))
    assert indice(destino)["basicos_repetidos_em_empresas"] == ["22333444"]  # o outro repetido não é da carga
    cadastro = cnpj.carregar_cadastro(destino, da_carga())
    classes = {publico["classe"] for publico in fornecedores.identificar(da_carga([registro(1, niFornecedor=ficticio.INDUSTRIA)]),
                                                                         cadastro).publicos}
    assert classes == {p.SEM_CONFIRMACAO}


def test_repetidos_acima_do_teto_param_a_leitura(tmp_path, receita):
    _com_empresas(receita, "Empresas5.zip", [empresa(f"5{i:07d}", "2054", "X") for i in range(cad.TETO_DE_REPETIDOS + 1)] * 2)
    destino = tmp_path / "cadastro"
    cnpj.baixar(MES, destino, receita.cliente(destino))
    with pytest.raises(cad.ArquivoInvalido, match="repetidos"):
        cnpj.cruzar(destino, basicos())
    assert not (destino / "indice_fornecedores.json").exists()


@pytest.mark.parametrize("nome,linhas", [
    ("Empresas3.zip", [("33444555", "DISTRIBUIDORA MODELO LTDA", "2062")]),
    ("Empresas3.zip", [empresa("33444555", "LTDA", "DISTRIBUIDORA MODELO")]),
    ("Simples.zip", [("33444555", "S", "", "", "TALVEZ", "", "")]),
    ("Simples.zip", [("DISTRIBUIDORA", "S", "", "", "N", "", "")]),
])
def test_leiaute_diferente_para_sem_mostrar_a_linha(tmp_path, receita, nome, linhas):
    _com_empresas(receita, nome, linhas)
    destino = tmp_path / "cadastro"
    cnpj.baixar(MES, destino, receita.cliente(destino))
    with pytest.raises(cad.ArquivoInvalido, match="fora do leiaute") as parada:
        cnpj.cruzar(destino, basicos())
    assert nome in str(parada.value) and sem_identificador(str(parada.value)) and "TALVEZ" not in str(parada.value)


def test_natureza_nova_na_tabela_da_receita_aparece_no_resumo(tmp_path, receita):
    receita.arquivos["Naturezas.zip"] = zipado([("2054", "Sociedade de exemplo"), ("9876", "Natureza criada depois")])
    destino = tmp_path / "cadastro"
    cnpj.baixar(MES, destino, receita.cliente(destino))
    assert cnpj.atualizar_socios(destino, basicos(), receita.cliente(destino))["naturezas_fora_da_tabela"] == ["9876"]


# ---------- versão dos arquivos ----------

@pytest.fixture
def cruzada(pasta, receita) -> Path:
    cnpj.atualizar_socios(pasta, basicos(), receita.cliente(pasta))
    receita.pedidos.clear()
    return pasta


@pytest.mark.parametrize("nome,linhas,natureza,mei", [
    ("Empresas3.zip", [empresa("33444555", "2135", "DISTRIBUIDORA MODELO LTDA")], "2135", None),
    ("Simples.zip", [("33444555", "S", "20200101", "00000000", "S", "20200101", "00000000")], "2062", "S"),
])
def test_arquivo_novo_da_receita_descarta_o_indice_inteiro(cruzada, receita, nome, linhas, natureza, mei):
    _com_empresas(receita, nome, linhas)
    assert cnpj.baixar(MES, cruzada, receita.cliente(cruzada))["baixados"] == 1
    with pytest.raises(fornecedores.CruzamentoIncompleto, match="7 de 7"):
        cnpj.carregar_cadastro(cruzada, da_carga())
    avisos = []
    with pytest.raises(fornecedores.CruzamentoIncompleto):
        cnpj.cruzar(cruzada, basicos(), avisar=avisos.append)
    assert [aviso for aviso in avisos if "outra versão" in aviso]
    feito = indice(cruzada)
    assert (feito["natureza"]["33444555"], feito["opcao_mei"]["33444555"], feito["socios"]) == (natureza, mei, {})


def test_socios_republicados_descartam_o_indice(cruzada, receita):
    receita.arquivos["Socios3.zip"] = zipado([socio("33444555")])
    cnpj.baixar(MES, cruzada, receita.cliente(cruzada))
    with pytest.raises(fornecedores.CruzamentoIncompleto):
        cnpj.carregar_cadastro(cruzada, da_carga())
    cnpj.atualizar_socios(cruzada, basicos(), receita.cliente(cruzada))
    assert indice(cruzada)["socios"]["33444555"] == [1, "2"]


@pytest.mark.parametrize("nome", ["Empresas3.zip", "Simples.zip"])
def test_arquivo_adulterado_em_disco_para_tudo(cruzada, nome):
    _virar_ultimo_byte(cruzada / nome)
    novo = frozenset({"55666777"})
    for ler_cadastro in (lambda: cnpj.carregar_cadastro(cruzada, da_carga()), lambda: cnpj.cruzar(cruzada, basicos()),
                         lambda: cnpj.cruzar(cruzada, basicos() | novo)):
        antes = (cruzada / "indice_fornecedores.json").read_bytes()
        with pytest.raises((coleta.ErroDeColeta, fornecedores.CruzamentoIncompleto), match=f"{nome}: o SHA-256"):
            ler_cadastro()
        assert (cruzada / "indice_fornecedores.json").read_bytes() == antes


def test_download_pela_metade_nao_mistura_versoes(cruzada, receita):
    _com_empresas(receita, "Empresas3.zip", [empresa("33444555", "2135", "X")])
    _com_empresas(receita, "Empresas7.zip", [empresa("77888999", "2135", "X")])
    receita.falhas["Empresas7.zip"] = [404]
    with pytest.raises(DownloadInvalido):
        cnpj.baixar(MES, cruzada, receita.cliente(cruzada))
    for ler_cadastro in (lambda: cnpj.carregar_cadastro(cruzada, da_carga()), lambda: cnpj.cruzar(cruzada, basicos())):
        with pytest.raises(cnpj.CadastroInvalido, match="baixar"):
            ler_cadastro()


@pytest.mark.parametrize("estrago", [
    lambda c: (c / "manifesto.json").unlink(),
    lambda c: (c / "manifesto.json").write_text("{", encoding="utf-8"),
    lambda c: gravar(c / "manifesto.json", {"mes": MES}),
    lambda c: gravar(c / "manifesto.json", {**ler(c / "manifesto.json"), "arquivos": []}),
    lambda c: (c / "Empresas1.zip").unlink(),
], ids=["sem-manifesto", "quebrado", "vazio", "outro-formato", "sem-arquivo"])
def test_pasta_sem_cadastro_inteiro_pede_o_download(cruzada, estrago):
    estrago(cruzada)
    for ler_cadastro in (lambda: cnpj.carregar_cadastro(cruzada, da_carga()), lambda: cnpj.cruzar(cruzada, basicos())):
        with pytest.raises((cnpj.CadastroInvalido, m15.MedicaoInterrompida), match="baixar"):
            ler_cadastro()


@pytest.mark.parametrize("mudanca", [
    {"socios": {**SOCIOS_ESPERADOS, "33444555": [2, NOME_DE_SOCIO]}}, {"nomes": {"33444555": "DISTRIBUIDORA MODELO LTDA"}},
    {"natureza": {"33444555": "DISTRIBUIDORA MODELO LTDA"}}, {"natureza": {ficticio.CPF: "2062"}}, {"mes": "2026-12"},
    {"opcao_mei": {}}, {"socios": {"33444555": [-1, "2"]}}, {"arquivos_sha256": None},
], ids=["nome-no-tipo", "campo-a-mais", "nome-na-natureza", "cpf", "outro-mes", "cobertura", "negativo", "sem-sha"])
def test_indice_fora_do_formato_nao_e_lido_nem_gravado(cruzada, mudanca):
    estragado = {**indice(cruzada), **mudanca}
    with pytest.raises(cnpj.CadastroInvalido) as parada:
        cnpj._gravar_indice(cruzada, ler(cruzada / "manifesto.json"), estragado)
    assert sem_identificador(str(parada.value)) and indice(cruzada)["socios"] == SOCIOS_ESPERADOS
    gravar(cruzada / "indice_fornecedores.json", estragado)
    with pytest.raises(cnpj.CadastroInvalido, match="indice_fornecedores.json") as parada:
        cnpj.carregar_cadastro(cruzada, da_carga())
    assert sem_identificador(str(parada.value))


# ---------- leitura na geração ----------

def test_carregar_da_o_mesmo_cadastro_e_le_razao_social_so_em_memoria(cruzada, receita):
    cadastro = cnpj.carregar_cadastro(cruzada, da_carga())
    assert (cadastro.mes, cadastro.natureza, cadastro.opcao_mei) == (MES, ficticio.NATUREZA, ficticio.OPCAO_MEI)
    assert cadastro.socios == {basico: quadro for basico, quadro in SOCIOS_ESPERADOS.items() if quadro}
    assert cadastro.ler_razoes_sociais(frozenset({"33444555"})) == ficticio.razoes({"33444555": "DISTRIBUIDORA MODELO LTDA"})
    assert receita.pedidos == [] and fornecedores.cadastro_do_mes(cruzada, da_carga()).natureza == cadastro.natureza


def test_razao_social_so_e_pedida_para_quem_a_regra_exibe(cruzada, monkeypatch):
    pedidos, original = [], fornecedores.razoes_sociais

    def anotar(blocos, pedidos_basicos, **opcoes):
        pedidos.append(pedidos_basicos)
        return original(blocos, pedidos_basicos, **opcoes)
    monkeypatch.setattr(fornecedores, "razoes_sociais", anotar)
    fornecedores.identificar(da_carga(), cnpj.carregar_cadastro(cruzada, da_carga()))
    assert set(pedidos) == {frozenset({"22333444", "33444555", "77888999", "88999000"})}


@pytest.mark.parametrize("campo", ["socios", "tudo"])
def test_um_cnpj_fora_do_indice_para_sem_dizer_qual(cruzada, campo):
    feito = indice(cruzada)
    for nome in ("socios",) if campo == "socios" else ("natureza", "opcao_mei", "socios"):
        del feito[nome]["22333444"]
    gravar(cruzada / "indice_fornecedores.json", feito)
    with pytest.raises(fornecedores.CruzamentoIncompleto) as parada:
        cnpj.carregar_cadastro(cruzada, da_carga(), coleta=Path("dados/coleta_fase1"))
    mensagem = str(parada.value)
    assert "1 de 7 CNPJs básicos" in mensagem and sem_identificador(mensagem)
    assert "atualizar-socios --mes 2026-11" in mensagem and "--coleta" in mensagem


def test_comando_da_pasta_padrao_nao_repete_a_pasta():
    comum = "python -m observatorio.cnpj atualizar-socios --mes 2026-11"
    assert cnpj.comando("atualizar-socios", cnpj.pasta_do_mes(MES), MES) == comum
    com_base = cnpj.comando("atualizar-socios", cnpj.pasta_do_mes(MES), MES, Path("dados/coleta"), Path("build/minha versao"))
    assert com_base == f'{comum} --coleta dados/coleta --base-release "build/minha versao"'


# ---------- intermediários da investigação ----------

def _intermediarios(pasta: Path, receita: Receita, **mudancas) -> None:
    """Os arquivos locais das medições 15 e 16, na forma em que elas os gravam."""
    todos = sorted(basicos())
    arquivos = [{"nome": nome, "etag": receita.etag(nome)} for nome in DE_SOCIOS]
    contagem = {basico: quadro for basico, quadro in SOCIOS_ESPERADOS.items() if quadro}
    da_16 = {"mes": MES, "feito_em": "2099-01-02T00:00:00Z", "segundos": 900.0, "interesse": todos, "natureza": ficticio.NATUREZA,
             "opcao_mei": ficticio.OPCAO_MEI, "basicos_repetidos_em_empresas": ["55666777"],
             "arquivos": [{"nome": nome, "sha256_confere": True} for nome in BAIXADOS if nome != "Naturezas.zip"]}
    gravados = {"precos_conferencia.json": da_16,
                "precos_socios.json": {"mes": MES, "interesse": todos, "arquivos": arquivos, "contagem": contagem},
                "socios_da_amostra.json": {"mes": MES, "arquivos": arquivos, "contagem": contagem}, **mudancas}
    for nome, conteudo in gravados.items():
        if conteudo is not None:
            gravar(pasta / nome, conteudo)


def test_contagens_da_investigacao_evitam_a_rede(pasta, receita, monkeypatch):
    _intermediarios(pasta, receita)
    monkeypatch.setattr(m15, "ler_empresas", lambda *a, **k: pytest.fail("releu Empresas"))
    resumo = cnpj.cruzar(pasta, basicos())
    assert (resumo["cadastro_da_investigacao"], resumo["socios_da_investigacao"], resumo["lidos_dos_arquivos"]) == (7, 7, 0)
    feito = indice(pasta)
    assert feito["natureza"] == {**ficticio.NATUREZA, "44555666": None} and feito["socios"] == SOCIOS_ESPERADOS
    assert feito["basicos_repetidos_em_empresas"] == []  # o repetido da investigação não é desta carga
    assert receita.pedidos == [] and not cnpj.atualizar_socios(pasta, basicos())["requisicoes_a_receita"]


def test_amostra_da_medicao_15_so_vale_para_quem_ela_achou(pasta, receita, monkeypatch):
    _intermediarios(pasta, receita, **{"precos_conferencia.json": None, "precos_socios.json": None})
    interesses = _anotar_interesses(monkeypatch)
    achados = frozenset({"33444555", "11222333"})
    assert cnpj.cruzar(pasta, achados)["socios_da_investigacao"] == 2
    cnpj.atualizar_socios(pasta, basicos(), receita.cliente(pasta))
    # Ela não diz quem procurou: de quem não aparece nela não dá para saber, e só esses são lidos.
    assert set(interesses) == {frozenset({"66777888", "44555666"})} and indice(pasta)["socios"] == SOCIOS_ESPERADOS


@pytest.mark.parametrize("nome", ["precos_socios.json", "socios_da_amostra.json"])
@pytest.mark.parametrize("mudanca", [{"mes": "2026-10"}, {"arquivos": [{"nome": "Socios0.zip", "etag": "outro"}]}, {"arquivos": None}])
def test_contagem_de_outra_versao_dos_socios_nao_e_aproveitada(pasta, receita, nome, mudanca):
    _intermediarios(pasta, receita)
    outro = ({"precos_socios.json", "socios_da_amostra.json"} - {nome}).pop()
    (pasta / outro).unlink()
    gravar(pasta / nome, {**ler(pasta / nome), **mudanca})
    with pytest.raises(fornecedores.CruzamentoIncompleto, match="7 de 7"):
        cnpj.cruzar(pasta, basicos())


@pytest.mark.parametrize("mudanca", [
    {"feito_em": "2020-01-01T00:00:00Z"},  # antes do download que está em disco
    {"arquivos": [{"nome": "Empresas0.zip", "sha256_confere": True}]}, {"mes": "2026-10"}, {"segundos": None}])
def test_conferencia_que_nao_prova_os_mesmos_arquivos_e_ignorada(pasta, receita, mudanca):
    _intermediarios(pasta, receita)
    errada = {**ler(pasta / "precos_conferencia.json"), "natureza": dict.fromkeys(basicos(), "2054"), **mudanca}
    gravar(pasta / "precos_conferencia.json", errada)
    resumo = cnpj.cruzar(pasta, basicos())
    assert (resumo["cadastro_da_investigacao"], resumo["lidos_dos_arquivos"]) == (0, 7)
    assert indice(pasta)["natureza"]["66777888"] == "2135"


# ---------- geração e anexos de ponta a ponta ----------

def _arvore(pasta: Path) -> dict[str, bytes]:
    return {a.relative_to(pasta).as_posix(): a.read_bytes() for a in pasta.rglob("*") if a.is_file()}


def test_da_coleta_nova_aos_anexos_com_nome_de_pessoa_juridica(cruzada, receita, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(fornecedores, "cadastro_local", lambda *_: pytest.fail("não era para ler o cache"))
    monkeypatch.setattr(gerar, "carga_do_cache", lambda: pytest.fail("não era para ler o cache"))
    da_coleta = ["--coleta", str(coletada(tmp_path / "coleta")), "--cnpj", str(cruzada)]
    site, anexos = tmp_path / "site", tmp_path / "anexos"
    assert gerar.main([*da_coleta, "--saida", str(site)]) == 0
    medidas = json.loads(capsys.readouterr().out)
    assert medidas["cadastro_do_cnpj"] == MES and medidas["fornecedores_por_classe"][p.PESSOA_JURIDICA] == 3
    classes = {linha["registro"]: linha["fornecedor_classe"] for linha in _linhas(site)}
    assert (classes[1], classes[37], classes[38]) == (p.PESSOA_JURIDICA, p.MEI, p.UMA_PESSOA)

    assert coletar.main(["preparar-release", "--site", str(site), "--destino", str(anexos), *da_coleta]) == 0
    assert coletar.main(["verificar-release", str(anexos)]) == 0
    saida = capsys.readouterr()
    assert sem_identificador(saida.out + saida.err)
    for pasta in (site, anexos):
        texto = _textos(pasta).upper()
        assert "DISTRIBUIDORA MODELO LTDA" in texto and "INDUSTRIA EXEMPLO S.A." in texto
        assert not [s for s in (*ficticio.PALAVRAS_SECRETAS, *ficticio.DOCUMENTOS_SECRETOS, CPF_DE_SOCIO) if s in texto]
    assert receita.pedidos == []  # nem a geração nem os anexos vão à Receita


def _linhas(site: Path) -> list[dict]:
    return [linha for arquivo in (site / "dados" / "parquet").rglob("*.parquet")
            for linha in pq.ParquetFile(arquivo).read().to_pylist()]


def test_site_com_o_indice_e_igual_ao_do_cadastro_em_memoria(cruzada, tmp_path):
    carga = coletar.carregar_carga(coletada(tmp_path / "coleta"))
    em_memoria = fornecedores.CadastroDoMes(
        mes=MES, natureza=ficticio.NATUREZA, opcao_mei=ficticio.OPCAO_MEI, socios=ficticio.SOCIOS,
        ler_razoes_sociais=lambda pedidos: ficticio.razoes({basico: RAZOES[basico] for basico in pedidos}))
    gerar.gerar(carga, em_memoria, tmp_path / "a")
    gerar.gerar(carga, cnpj.carregar_cadastro(cruzada, precos.juntar(carga.lotes)["registros"]), tmp_path / "b")
    assert _arvore(tmp_path / "a") == _arvore(tmp_path / "b")


def test_geracao_com_cnpj_fora_do_indice_nao_grava_nada(pasta, receita, tmp_path):
    so_um = coletada(tmp_path / "um", pdms=[600])  # um fornecedor só
    cnpj.atualizar_socios(pasta, cnpj.basicos_da_carga(so_um), receita.cliente(pasta))
    assert gerar.main(["--coleta", str(so_um), "--cnpj", str(pasta), "--saida", str(tmp_path / "site-um")]) == 0
    receita.pedidos.clear()
    todos = coletada(tmp_path / "todos", pdms=[500, 600])
    with pytest.raises(fornecedores.CruzamentoIncompleto, match="6 de 7") as parada:
        gerar.main(["--coleta", str(todos), "--cnpj", str(pasta), "--saida", str(tmp_path / "site")])
    assert todos.as_posix() in str(parada.value) and sem_identificador(str(parada.value))
    assert not (tmp_path / "site").exists() and receita.pedidos == []


def test_cnpj_sem_coleta_usa_a_carga_do_cache(cruzada, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(gerar, "carga_do_cache", ficticio.carga)
    assert cnpj.basicos_da_carga(None) == basicos()
    assert gerar.main(["--cnpj", str(cruzada), "--saida", str(tmp_path / "site")]) == 0
    assert json.loads(capsys.readouterr().out)["registros_por_classe_de_fornecedor"][p.PESSOA_JURIDICA] > 0


def test_cnpj_e_sem_cadastro_juntos_sao_recusados(cruzada, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(coletar, "carregar_carga", lambda pasta: pytest.fail("leu a coleta antes de recusar"))
    juntos = ["--coleta", str(tmp_path / "coleta"), "--cnpj", str(cruzada), "--sem-cadastro"]
    with pytest.raises(SystemExit) as parada:
        gerar.main([*juntos, "--saida", str(tmp_path / "site")])
    assert parada.value.code == 2 and not (tmp_path / "site").exists()
    assert "--cnpj" in (erro := capsys.readouterr().err) and "--sem-cadastro" in erro and "juntos" in erro
    argumentos = ["preparar-release", "--site", str(tmp_path / "site"), "--destino", str(tmp_path / "anexos"), *juntos]
    assert coletar.main(argumentos) == coletar.SAIDA_ERRO
    assert "juntos" in capsys.readouterr().err and not (tmp_path / "anexos").exists()


def test_release_recusa_site_gerado_com_outro_cadastro(cruzada, tmp_path, capsys):
    da_coleta = ["--coleta", str(coletada(tmp_path / "coleta"))]
    com, sem = [*da_coleta, "--cnpj", str(cruzada)], [*da_coleta, "--sem-cadastro"]
    for i, (na_geracao, nos_anexos) in enumerate(((sem, com), (com, sem))):
        site, anexos = tmp_path / f"site{i}", tmp_path / f"anexos{i}"
        gerar.main([*na_geracao, "--saida", str(site)])
        assert coletar.main(["preparar-release", "--site", str(site), "--destino", str(anexos), *nos_anexos]) == coletar.SAIDA_ERRO
        assert "outro cadastro" in capsys.readouterr().err and not anexos.exists()


# ---------- linha de comando ----------

@pytest.fixture
def linha_de_comando(receita, monkeypatch) -> Receita:
    monkeypatch.setattr(coletar, "transporte_urllib", receita.transporte)
    monkeypatch.setattr(coletar, "transporte_em_fluxo_urllib", receita.em_fluxo)
    monkeypatch.setattr(coletar.time, "sleep", lambda segundos: None)
    return receita


def test_comandos_do_cadastro_na_ordem(linha_de_comando, tmp_path, capsys):
    do_mes = ["--mes", MES, "--pasta", str(tmp_path / "cadastro")]
    da_coleta = [*do_mes, "--coleta", str(coletada(tmp_path / "coleta"))]
    assert cnpj.main(["baixar", *do_mes]) == 0
    assert json.loads(capsys.readouterr().out)["baixados"] == 12
    assert cnpj.main(["cruzar", *da_coleta, "--sem-rede"]) == coletar.SAIDA_ERRO
    faltou = capsys.readouterr()
    assert "7 de 7" in faltou.err and faltou.out == "" and linha_de_comando.pedidos[-1] == "Simples.zip"
    assert cnpj.main(["atualizar-socios", *da_coleta]) == 0
    assert json.loads(capsys.readouterr().out)["requisicoes_a_receita"] == 10
    assert cnpj.main(["cruzar", *da_coleta]) == 0
    pronto = capsys.readouterr()
    assert json.loads(pronto.out)["socios_que_faltavam"] == 0
    assert sem_identificador(faltou.err + pronto.out + pronto.err)


def test_comando_diz_a_diferenca_entre_retomar_e_corrigir(linha_de_comando, tmp_path, capsys):
    do_mes = ["--mes", MES, "--pasta", str(tmp_path / "cadastro")]
    linha_de_comando.falhas["Empresas2.zip"] = [403] * 3
    assert cnpj.main(["baixar", *do_mes]) == coletar.SAIDA_ERRO and "bloque" in capsys.readouterr().err
    assert cnpj.main(["baixar", *do_mes]) == coletar.SAIDA_ERRO and "--depois-de-bloqueio" in capsys.readouterr().err
    assert cnpj.main(["baixar", *do_mes, "--depois-de-bloqueio"]) == 0
    de_outro_mes = ["cruzar", "--mes", "2026-12", "--pasta", str(tmp_path / "cadastro"), "--coleta", str(tmp_path)]
    assert cnpj.main(de_outro_mes) == coletar.SAIDA_ERRO and "outro mês" in capsys.readouterr().err
    assert cnpj.main(["atualizar-socios", *do_mes, "--coleta", str(tmp_path / "vazia")]) == coletar.SAIDA_ERRO
    assert "coleta" in capsys.readouterr().err


@pytest.mark.parametrize("passo", ["baixar", "atualizar-socios"])
@pytest.mark.parametrize("teto", [0, -1, coleta.carregar_catalogo()["fontes"][cnpj.DOMINIO]["teto"] + 1])
def test_teto_fora_da_faixa_e_recusado_antes_da_rede(linha_de_comando, tmp_path, capsys, passo, teto):
    assert cnpj.main([passo, "--mes", MES, "--pasta", str(tmp_path / "cadastro"), "--teto", str(teto)]) == coletar.SAIDA_ERRO
    assert "teto de requisições" in capsys.readouterr().err and linha_de_comando.pedidos == []


def test_teto_vale_para_o_download_e_para_os_socios(linha_de_comando, tmp_path, capsys):
    do_mes = ["--mes", MES, "--pasta", str(tmp_path / "cadastro")]
    da_coleta = [*do_mes, "--coleta", str(coletada(tmp_path / "coleta"))]
    assert cnpj.main(["baixar", *do_mes, "--teto", "5"]) == coletar.SAIDA_RETOMAVEL and len(linha_de_comando.pedidos) == 5
    assert cnpj.main(["baixar", *do_mes]) == 0
    linha_de_comando.pedidos.clear()
    assert cnpj.main(["atualizar-socios", *da_coleta, "--teto", "4"]) == coletar.SAIDA_RETOMAVEL and len(linha_de_comando.pedidos) == 4
    assert cnpj.main(["atualizar-socios", *da_coleta]) == 0
    assert cnpj.main(["atualizar-socios", *da_coleta, "--teto", "0"]) == coletar.SAIDA_ERRO  # nem com tudo coberto, sem pedido a fazer
    assert "teto de requisições" in capsys.readouterr().err


# ---------- com uma versão anterior ----------

@pytest.fixture
def versao(cruzada, tmp_path, capsys) -> Path:
    """Os anexos de uma publicação só da classe 7510, em que três fornecedores têm nome."""
    da_coleta = ["--coleta", str(coletada(tmp_path / "coleta1", classes=[7510])), "--cnpj", str(cruzada)]
    assert gerar.main([*da_coleta, "--saida", str(tmp_path / "site1")]) == 0
    assert coletar.main(["preparar-release", "--site", str(tmp_path / "site1"), "--destino", str(tmp_path / "anexos1"), *da_coleta]) == 0
    capsys.readouterr()
    return tmp_path / "anexos1"


@pytest.fixture
def segunda(tmp_path) -> Path:
    """Uma coleta só da classe 8110, em que aparece um fornecedor."""
    return coletada(tmp_path / "coleta2", classes=[8110])


def test_versao_anterior_soma_quem_tem_nome_nas_classes_mantidas(versao, segunda, tmp_path):
    assert cnpj.basicos_da_carga(segunda) == {"33444555"}
    assert cnpj.basicos_da_carga(segunda, versao) == {"22333444", "33444555", "77888999"}  # quem está sem nome não tem CNPJ na versão
    de_novo = coletada(tmp_path / "coleta3", classes=[7510, 8110])
    assert cnpj.basicos_da_carga(de_novo, versao) == cnpj.basicos_da_carga(de_novo)  # nada é mantido


def test_geracao_para_e_o_comando_sugerido_resolve(linha_de_comando, versao, segunda, tmp_path, capsys):
    """O cadastro novo foi cruzado só com a coleta nova. Falta conferir quem tem nome na classe mantida."""
    nova = tmp_path / "outro cadastro" / MES
    cnpj.baixar(MES, nova, linha_de_comando.cliente(nova))
    cnpj.atualizar_socios(nova, cnpj.basicos_da_carga(segunda), linha_de_comando.cliente(nova))
    linha_de_comando.pedidos.clear()
    opcoes = ["--coleta", str(segunda), "--cnpj", str(nova), "--base-release", str(versao)]
    with pytest.raises(fornecedores.CruzamentoIncompleto, match="2 de 3 CNPJs básicos da carga e das classes mantidas") as parada:
        gerar.main([*opcoes, "--saida", str(tmp_path / "site2")])
    preparar = ["preparar-release", "--site", str(tmp_path / "site1"), "--destino", str(tmp_path / "anexos2"), *opcoes]
    assert coletar.main(preparar) == coletar.SAIDA_ERRO
    mensagem = str(parada.value)
    assert mensagem in (erro := capsys.readouterr().err) and sem_identificador(mensagem + erro)
    assert not (tmp_path / "site2").exists() and linha_de_comando.pedidos == []

    sugerido = shlex.split(mensagem.split("Rode: ")[1].split(" (")[0])
    assert sugerido[:4] == ["python", "-m", "observatorio.cnpj", "atualizar-socios"] and "--base-release" in sugerido
    assert cnpj.main(["cruzar", *sugerido[4:]]) == coletar.SAIDA_ERRO  # sem rede, faltam os sócios, e a mensagem é a mesma
    assert "--base-release" in capsys.readouterr().err
    assert cnpj.main(sugerido[3:]) == 0
    pronto = capsys.readouterr()
    assert json.loads(pronto.out)["cnpjs_basicos"] == 3 and sem_identificador(pronto.out + pronto.err)
    assert cnpj.main(["cruzar", *sugerido[4:]]) == 0
    assert gerar.main([*opcoes, "--saida", str(tmp_path / "site2")]) == 0


@pytest.mark.parametrize("estrago", [lambda v: _virar_byte(v / "classe-7510-2026.parquet"), lambda v: (v / "extra.txt").write_text("x"),
                                     shutil.rmtree], ids=["parquet", "extra", "sem-pasta"])
@pytest.mark.parametrize("passo", ["cruzar", "atualizar-socios"])
def test_versao_anterior_adulterada_para_o_cruzamento_antes_da_coleta(linha_de_comando, cruzada, versao, segunda, monkeypatch, capsys,
                                                                      estrago, passo):
    estrago(versao)
    antes = indice(cruzada)
    monkeypatch.setattr(coletar, "carregar_carga", lambda pasta: pytest.fail("leu a coleta com uma base inválida"))
    monkeypatch.setattr(acervo, "ler", lambda *_: pytest.fail("leu a base antes de conferir"))
    linha_de_comando.pedidos.clear()
    opcoes = ["--mes", MES, "--pasta", str(cruzada), "--coleta", str(segunda), "--base-release", str(versao)]
    assert cnpj.main([passo, *opcoes]) == coletar.SAIDA_ERRO
    saida = capsys.readouterr()
    assert saida.err and saida.out == "" and sem_identificador(saida.err)
    assert linha_de_comando.pedidos == [] and indice(cruzada) == antes


@pytest.mark.parametrize("fonte", [lambda: Fonte(registros=[]),
                                   lambda: Fonte(materiais=[{**material, "statusPdm": False} for material in MATERIAIS])],
                         ids=["sem-registro", "sem-pdm-ativo"])
def test_classe_que_voltou_vazia_passa_do_cadastro_aos_anexos(linha_de_comando, cruzada, tmp_path, capsys, fonte):
    """A base tem as duas classes. A coleta nova pede só a 8110, que esvaziou: ela sai, e a 7510 é conferida e mantida."""
    do_mes = ["--mes", MES, "--pasta", str(cruzada)]
    primeira = ["--coleta", str(coletada(tmp_path / "coleta1", classes=[7510, 8110])), "--cnpj", str(cruzada)]
    assert gerar.main([*primeira, "--saida", str(tmp_path / "site1")]) == 0
    assert coletar.main(["preparar-release", "--site", str(tmp_path / "site1"), "--destino", str(tmp_path / "anexos1"), *primeira]) == 0
    rodar(tmp_path / "coleta2", fonte(), classes=[8110])
    nova = ["--coleta", str(tmp_path / "coleta2")]
    com_base = [*nova, "--base-release", str(tmp_path / "anexos1")]
    capsys.readouterr()

    for passo in ("cruzar", "atualizar-socios"):
        assert cnpj.main([passo, *do_mes, *nova]) == coletar.SAIDA_ERRO and "nenhum registro" in capsys.readouterr().err
        assert cnpj.main([passo, *do_mes, *com_base]) == 0
        assert json.loads(capsys.readouterr().out)["cnpjs_basicos"] == 3  # os que têm nome na 7510
    opcoes = [*com_base, "--cnpj", str(cruzada)]
    assert gerar.main([*opcoes, "--saida", str(tmp_path / "site2")]) == 0
    assert coletar.main(["preparar-release", "--site", str(tmp_path / "site2"), "--destino", str(tmp_path / "anexos2"), *opcoes]) == 0
    assert {linha["classe"] for linha in _linhas(tmp_path / "site2")} == {7510}


@pytest.mark.parametrize("passo", ["cruzar", "atualizar-socios"])
def test_cruzamento_recusa_a_coleta_vazia_que_esvaziaria_o_acervo(linha_de_comando, cruzada, versao, tmp_path, capsys, passo):
    rodar(tmp_path / "coleta2", Fonte(registros=[]), classes=[7510])  # a única classe da versão anterior
    opcoes = ["--mes", MES, "--pasta", str(cruzada), "--coleta", str(tmp_path / "coleta2"), "--base-release", str(versao)]
    assert cnpj.main([passo, *opcoes]) == coletar.SAIDA_ERRO
    saida = capsys.readouterr()
    assert "ficaria vazio" in saida.err and saida.out == ""


def test_carga_sem_nenhum_cnpj_nao_precisa_do_indice(linha_de_comando, tmp_path, capsys):
    """Só pessoas físicas: não há o que cruzar, e nenhum índice é gravado."""
    so_pessoas = [registro(chave, niFornecedor=ficticio.CPF, nomeFornecedor=ficticio.NOMES_SECRETOS["pf"]) for chave in (1, 2)]
    do_mes, coleta_nova = tmp_path / "cadastro", coletada(tmp_path / "coleta", so_pessoas, pdms=[500])
    assert cnpj.main(["baixar", "--mes", MES, "--pasta", str(do_mes)]) == 0
    assert cnpj.main(["atualizar-socios", "--mes", MES, "--pasta", str(do_mes), "--coleta", str(coleta_nova)]) == 0
    assert not (do_mes / "indice_fornecedores.json").exists()
    capsys.readouterr()
    assert gerar.main(["--coleta", str(coleta_nova), "--cnpj", str(do_mes), "--saida", str(tmp_path / "site")]) == 0
    assert json.loads(capsys.readouterr().out)["registros_por_classe_de_fornecedor"] == {p.PESSOA_FISICA: 2}


# ---------- CNPJ básico repetido em Empresas ----------

OUTRA_RAZAO = "SEGUNDA RAZAO ESCONDIDA LTDA"


@pytest.fixture(params=["no-mesmo-arquivo", "em-dois-arquivos"])
def com_repetido(request, tmp_path) -> Path:
    """O cadastro em que a distribuidora aparece duas vezes, com razões sociais diferentes. Acontece no cadastro real."""
    arquivos = arquivos_da_receita()
    dela, outra = empresa("33444555", "2062", "DISTRIBUIDORA MODELO LTDA"), empresa("33444555", "2062", OUTRA_RAZAO)
    if request.param == "no-mesmo-arquivo":
        arquivos["Empresas3.zip"] = zipado([dela, outra])
    else:
        arquivos["Empresas9.zip"] = zipado([outra])
    receita, destino = Receita(arquivos), tmp_path / "repetido" / MES
    cnpj.baixar(MES, destino, receita.cliente(destino))
    cnpj.atualizar_socios(destino, basicos(), receita.cliente(destino))
    return destino


def test_retirada_de_cnpj_repetido_em_empresas_nao_para_a_geracao(com_repetido):
    """E as duas razões sociais entram na guarda, com ele na coleta nova ou fora dela."""
    so_a_industria = da_carga([registro(1, niFornecedor=ficticio.INDUSTRIA, nomeFornecedor="INDUSTRIA EXEMPLO S/A")])
    pedidos = Retiradas(frozenset({"33444555"}), pedidos=1)
    for registros in (da_carga(), so_a_industria):
        guarda = fornecedores.identificar(registros, cnpj.carregar_cadastro(com_repetido, registros), pedidos).guarda
        assert guarda.achado("Distribuidora Modelo Ltda") == guarda.achado(OUTRA_RAZAO.title()) == "nome"


def test_quem_passa_a_repetido_perde_o_nome_na_classe_mantida(com_repetido, versao, tmp_path):
    """Só a versão anterior o mostra: a coleta nova traz outro fornecedor, com uma das razões sociais dele na marca."""
    da_industria = {"codigoItemCatalogo": 200, "codigoPdm": 600, "codigoClasse": 8110, "niFornecedor": ficticio.INDUSTRIA,
                    "nomeFornecedor": "INDUSTRIA EXEMPLO S/A"}
    novos = [registro(101, **da_industria, marca=OUTRA_RAZAO.title()), registro(102, **da_industria, marca="OUTRA")]
    opcoes = ["--coleta", str(coletada(tmp_path / "coleta2", novos, classes=[8110])), "--cnpj", str(com_repetido),
              "--base-release", str(versao)]
    assert "DISTRIBUIDORA" in _textos(versao)
    assert gerar.main([*opcoes, "--saida", str(tmp_path / "site2")]) == 0
    assert coletar.main(["preparar-release", "--site", str(tmp_path / "site2"), "--destino", str(tmp_path / "anexos2"), *opcoes]) == 0
    linhas = {linha["registro"]: linha for linha in _linhas(tmp_path / "site2")}
    assert (linhas[1]["fornecedor_classe"], linhas[1]["fornecedor_nome"]) == (p.SEM_CONFIRMACAO, None)
    assert (linhas[101]["marca"], linhas[102]["marca"], linhas[102]["fornecedor_documento"]) == (None, "OUTRA", ficticio.INDUSTRIA)
    for pasta in (tmp_path / "site2", tmp_path / "anexos2"):
        texto = _textos(pasta).upper()
        assert not [s for s in ("DISTRIBUIDORA", "ESCONDIDA", ficticio.DISTRIBUIDORA) if s in texto]


def test_nome_ambiguo_que_o_indice_nao_marcou_para_a_geracao(com_repetido):
    """Quem tem nome nunca é um repetido. Se o índice e os arquivos discordam, não dá para escolher uma das razões sociais."""
    cadastro = replace(cnpj.carregar_cadastro(com_repetido, da_carga()), repetidos=frozenset())
    with pytest.raises(fornecedores.CruzamentoIncompleto, match="mais de uma razão social") as parada:
        fornecedores.identificar(da_carga(), cadastro)
    assert sem_identificador(str(parada.value)) and "ESCONDIDA" not in str(parada.value)


def test_interrupcao_pelo_teclado_e_retomavel(linha_de_comando, tmp_path, capsys, monkeypatch):
    def interromper(*_, **__):
        raise KeyboardInterrupt
    monkeypatch.setattr(cnpj, "baixar_arquivo", interromper)
    assert cnpj.main(["baixar", "--mes", MES, "--pasta", str(tmp_path / "c")]) == coletar.SAIDA_RETOMAVEL
    assert "mesmo comando" in capsys.readouterr().err


# ---------- arquivos reais de 2026-11, só na máquina que os tem ----------

REAL = RAIZ / "dados" / "cnpj" / MES
PECAS_REAIS = [REAL / nome for nome in ("manifesto.json", "precos_conferencia.json", "precos_socios.json", "Simples.zip")]
CONTA_REAL = coleta.PASTA_CACHE / "_orcamento" / f"{m14.DOMINIO}.json"


@pytest.fixture
def pasta_real(tmp_path):
    """Pasta à parte para os arquivos reais, apagada no fim: o pytest guardaria os CNPJs básicos na temporária dele."""
    destino = tmp_path / MES
    yield destino
    shutil.rmtree(destino, ignore_errors=True)


@pytest.mark.skipif(not all(peca.is_file() for peca in [*PECAS_REAIS, CONTA_REAL]), reason="sem os arquivos de 2026-11 em dados/cnpj")
def test_cadastro_real_cobre_a_carga_do_cache_sem_nenhuma_requisicao(pasta_real):
    antes = {a.name: (a.stat().st_size, a.stat().st_mtime_ns) for a in REAL.iterdir()}, CONTA_REAL.read_bytes()
    destino = pasta_real
    destino.mkdir()
    for arquivo in REAL.iterdir():
        if arquivo.suffix == ".zip":
            try:
                os.link(arquivo, destino / arquivo.name)  # 1,7 GB: outro nome para o mesmo arquivo, sem copiar
            except OSError:
                pytest.skip("a pasta temporária está em outro volume")
        elif arquivo.name in ("manifesto.json", "precos_conferencia.json", "precos_socios.json"):
            shutil.copy(arquivo, destino)
    registros = precos.juntar(gerar.carga_do_cache().lotes)["registros"]
    do_cache = frozenset(m16.interesse(m16.agrupar_fornecedores(registros)))
    resumo = cnpj.cruzar(destino, do_cache)
    assert (resumo["cnpjs_basicos"], resumo["requisicoes_a_receita"], resumo["naturezas_fora_da_tabela"]) == (len(do_cache), 0, [])
    novo, local = cnpj.carregar_cadastro(destino, registros), fornecedores.cadastro_local(registros)
    # assert sobre um valor lógico: uma falha não pode imprimir os CNPJs reais
    iguais = {campo: getattr(novo, campo) == getattr(local, campo) for campo in ("mes", "natureza", "opcao_mei", "socios")}
    assert iguais == {"mes": True, "natureza": True, "opcao_mei": True, "socios": True}
    assert novo.repetidos == local.repetidos & do_cache or pytest.fail("repetidos diferentes", pytrace=False)
    assert not (destino / "execucoes").exists()
    depois = {a.name: (a.stat().st_size, a.stat().st_mtime_ns) for a in REAL.iterdir()}, CONTA_REAL.read_bytes()
    assert depois == antes or pytest.fail("a pasta real ou a conta de requisições mudou", pytrace=False)


def test_modulo_nao_repete_leiaute_nem_regra_da_investigacao():
    texto = Path(cnpj.__file__).read_text(encoding="utf-8")
    assert not re.search(r"celulas|csv\.reader|zlib|COLUNA_|\"2135\"|\"2062\"", texto)
