"""Medição 14: onde estão os arquivos abertos do CNPJ da Receita Federal e o que eles pesam.

Primeiro passo da fase 1. O cruzamento com o cadastro do CNPJ decide quem é empresário individual
ou MEI, e só depois dele o site pode exibir nome de fornecedor. Este script não baixa as bases:
segue o endereço da Receita até o compartilhamento de arquivos, lista as pastas por WebDAV
(PROPFIND), grava nome, tamanho e data de cada arquivo do mês mais recente e lê a tabela de
naturezas jurídicas, um arquivo de 1,6 KB.

A listagem é texto vindo de fora: o XML é recusado se trouxer declaração de tipo ou entidade, e
nomes de pasta e arquivo só entram no resultado se forem nomes simples.

Rodar: python -m investigacao.m14_arquivos_do_cnpj
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
import urllib.parse
import zipfile
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from investigacao.coleta import ErroDeColeta
from investigacao.comum import Medicao, gravar
from investigacao.texto import sem_acentos

RAIZ_RECEITA = "https://arquivos.receitafederal.gov.br/"
DOMINIO = "arquivos.receitafederal.gov.br"
# Propriedades pedidas na listagem: data, tamanho, tipo (pasta ou arquivo), etag e soma de verificação.
CORPO_PROPFIND = (
    b'<?xml version="1.0" encoding="utf-8"?>'
    b'<d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns"><d:prop>'
    b"<d:getlastmodified/><d:getcontentlength/><d:resourcetype/><d:getetag/><oc:size/><oc:checksums/>"
    b"</d:prop></d:propfind>"
)
NS = {"d": "DAV:", "oc": "http://owncloud.org/ns"}
_TOKEN = re.compile(r"/index\.php/s/([A-Za-z0-9]{8,64})")
# Letras e dígitos (com acento), espaço, ponto, vírgula, hífen, sublinhado e parênteses; começa por letra ou dígito.
_NOME_SIMPLES = re.compile(r"[^\W_][\w .,()-]{0,150}")


# Caminho da pasta do CNPJ dentro do compartilhamento, achado ao listar pasta por pasta em 26/11/2026.
CAMINHO_CNPJ = ("Dados", "Cadastros", "CNPJ")
_MES = re.compile(r"20\d\d-(0[1-9]|1[0-2])")
_ARQUIVO = re.compile(r"([A-Za-z]+?)\d*\.zip")
LIMITE_TABELA = 1_000_000
USO = {
    "Empresas": "cruzamento: natureza jurídica de cada CNPJ básico",
    "Simples": "cruzamento: opção pelo MEI",
    "Naturezas": "cruzamento: nome de cada código de natureza jurídica",
    "Estabelecimentos": "não usado na fase 1: endereço e situação de cada estabelecimento",
    "Socios": "nunca baixado: nomes de sócios ficam fora do projeto",
}
USO_PADRAO = "não usado na fase 1: tabela auxiliar"


class ListagemInvalida(ErroDeColeta):
    """A resposta do PROPFIND não tem a forma esperada."""


def token_do_compartilhamento(url: str) -> str:
    """O identificador do compartilhamento público, tirado do endereço final do redirecionamento."""
    achado = _TOKEN.fullmatch(urllib.parse.urlsplit(url).path)
    if not achado:
        raise ListagemInvalida(f"Endereço sem identificador de compartilhamento: {url!r}")
    return achado.group(1)


def endereco_webdav(token: str, caminho: str = "") -> str:
    """Endereço WebDAV público de uma pasta do compartilhamento; cada parte do caminho vai codificada."""
    partes = [urllib.parse.quote(parte, safe="") for parte in caminho.strip("/").split("/") if parte]
    return f"https://{DOMINIO}/public.php/dav/files/{token}/" + "".join(parte + "/" for parte in partes)


def _texto(elemento, caminho: str):
    achado = elemento.find(caminho, NS)
    return achado.text.strip() if achado is not None and achado.text else None


def _caminho_decodificado(caminho: str) -> str:
    """Caminho sem codificação de URL e em forma Unicode composta, para comparar pedido e resposta."""
    return unicodedata.normalize("NFC", urllib.parse.unquote(caminho))


def ler_listagem(corpo: bytes, pasta: str) -> list[dict]:
    """Entradas de uma resposta 207 de PROPFIND com profundidade 1, sem a própria pasta.

    `pasta` é o caminho da pasta pedida, como em `endereco_webdav`. Cada entrada traz nome,
    se é pasta, tamanho em bytes, data de modificação em UTC, etag e soma de verificação.
    """
    if re.search(rb"<!(DOCTYPE|ENTITY)", corpo, re.IGNORECASE):
        raise ListagemInvalida("Listagem com declaração de tipo ou entidade")
    try:
        raiz = ET.fromstring(corpo)
    except ET.ParseError as erro:
        raise ListagemInvalida(f"XML ilegível: {erro}") from erro
    if raiz.tag != "{DAV:}multistatus":
        raise ListagemInvalida(f"Raiz inesperada: {raiz.tag[:80]}")
    prefixo = _caminho_decodificado(urllib.parse.urlsplit(pasta).path)
    entradas = []
    for resposta in raiz.findall("d:response", NS):
        href = _caminho_decodificado(urllib.parse.urlsplit(_texto(resposta, "d:href") or "").path)
        if not href.startswith(prefixo):
            raise ListagemInvalida(f"Entrada fora da pasta pedida: {href[:120]!r}")
        resto = href[len(prefixo):].strip("/")
        if not resto:
            continue
        if "/" in resto or not _NOME_SIMPLES.fullmatch(resto):
            raise ListagemInvalida(f"Nome fora do padrão: {resto[:120]!r}")
        prop = None
        for propstat in resposta.findall("d:propstat", NS):
            if (_texto(propstat, "d:status") or "").split(" ")[1:2] == ["200"]:
                prop = propstat.find("d:prop", NS)
        if prop is None:
            raise ListagemInvalida(f"Entrada sem propriedades: {resto!r}")
        e_pasta = prop.find("d:resourcetype/d:collection", NS) is not None
        tamanho = _texto(prop, "d:getcontentlength") or _texto(prop, "oc:size")
        data = _texto(prop, "d:getlastmodified")
        try:
            data = parsedate_to_datetime(data).strftime("%Y-%m-%dT%H:%M:%SZ") if data else None
        except (TypeError, ValueError) as erro:
            raise ListagemInvalida(f"Data ilegível em {resto!r}: {data[:60]!r}") from erro
        entradas.append({
            "nome": resto,
            "pasta": e_pasta,
            "bytes": int(tamanho) if tamanho and tamanho.isdigit() else None,
            "modificado_em": data,
            "etag": (_texto(prop, "d:getetag") or "").strip('"') or None,
            "soma": _texto(prop, "oc:checksums/oc:checksum"),
        })
    return sorted(entradas, key=lambda entrada: entrada["nome"])


def listar(m: Medicao, token: str, caminho: str = "") -> list[dict]:
    endereco = endereco_webdav(token, caminho)
    resposta = m.obter(endereco, metodo="PROPFIND", cabecalhos={"Depth": "1", "Content-Type": "application/xml"},
                       corpo=CORPO_PROPFIND)
    if resposta.status != 207:
        raise ListagemInvalida(f"PROPFIND em {caminho or '/'} devolveu {resposta.status}")
    return ler_listagem(resposta.corpo, endereco)


def mes_mais_recente(entradas: list[dict]) -> dict:
    """A pasta AAAA-MM mais recente. Arquivos soltos e pastas com outro nome não contam."""
    meses = [e for e in entradas if e["pasta"] and _MES.fullmatch(e["nome"])]
    if not meses:
        raise ListagemInvalida("Nenhuma pasta de mês (AAAA-MM) na pasta do CNPJ")
    return max(meses, key=lambda e: e["nome"])


def grupo_do_arquivo(nome: str) -> str:
    """Empresas3.zip pertence ao grupo Empresas; tabelas pequenas formam grupo próprio."""
    achado = _ARQUIVO.fullmatch(nome)
    if not achado:
        return "outro"
    return achado.group(1)


def resumir_arquivos(arquivos: list[dict]) -> list[dict]:
    """Tamanho e quantidade por grupo, com o papel de cada grupo no projeto."""
    grupos: dict[str, dict] = {}
    for arquivo in arquivos:
        grupo = grupo_do_arquivo(arquivo["nome"])
        linha = grupos.setdefault(grupo, {"grupo": grupo, "arquivos": 0, "bytes": 0, "uso": USO.get(grupo, USO_PADRAO)})
        linha["arquivos"] += 1
        linha["bytes"] += arquivo["bytes"] or 0
    return sorted(grupos.values(), key=lambda linha: linha["grupo"])


def ler_naturezas(corpo: bytes) -> list[dict]:
    """Tabela de naturezas jurídicas: um zip com um único CSV, separado por ponto e vírgula, em latin-1."""
    try:
        arquivo = zipfile.ZipFile(io.BytesIO(corpo))
    except zipfile.BadZipFile as erro:
        raise ListagemInvalida(f"Naturezas.zip ilegível: {erro}") from erro
    membros = arquivo.infolist()
    if len(membros) != 1 or membros[0].file_size > LIMITE_TABELA:
        raise ListagemInvalida(f"Naturezas.zip fora do esperado: {[(m.filename, m.file_size) for m in membros][:5]}")
    texto = arquivo.read(membros[0]).decode("latin-1")
    linhas = []
    for celulas in csv.reader(io.StringIO(texto), delimiter=";", quotechar='"'):
        if not celulas:
            continue
        if len(celulas) != 2 or not celulas[0].strip().isdigit():
            raise ListagemInvalida(f"Linha fora do padrão em Naturezas.zip: {celulas[:3]!r}")
        linhas.append({"codigo": celulas[0].strip(), "descricao": celulas[1].strip()})
    return linhas


def naturezas_com_nome_de_pessoa(naturezas: list[dict]) -> list[dict]:
    """Naturezas cuja descrição indica uma pessoa só: individual, unipessoal, pessoa física ou candidato.

    É um filtro de leitura para a decisão de mascaramento, não a regra em si. A sociedade limitada
    unipessoal, por exemplo, não tem código próprio e fica dentro de "Sociedade Empresária Limitada".
    """
    return [n for n in naturezas
            if re.search(r"individual|unipessoal|pessoa fisica|candidato", sem_acentos(n["descricao"]), re.IGNORECASE)]


def main() -> None:
    m = Medicao()
    inicial = m.obter(RAIZ_RECEITA)
    token = token_do_compartilhamento(inicial.url)

    # Desce da raiz do compartilhamento até a pasta do CNPJ, conferindo cada passo na listagem.
    caminho = ""
    for parte in CAMINHO_CNPJ:
        nomes = {e["nome"] for e in listar(m, token, caminho) if e["pasta"]}
        if parte not in nomes:
            raise ListagemInvalida(f"Pasta {parte!r} não encontrada em {caminho or '/'}: {sorted(nomes)}")
        caminho = f"{caminho}/{parte}".strip("/")
    entradas = listar(m, token, caminho)
    mes = mes_mais_recente(entradas)
    meses = sorted(e["nome"] for e in entradas if e["pasta"] and _MES.fullmatch(e["nome"]))
    arquivos = [e for e in listar(m, token, f"{caminho}/{mes['nome']}") if not e["pasta"]]

    pasta_do_mes = endereco_webdav(token, f"{caminho}/{mes['nome']}")
    resposta = m.obter(pasta_do_mes + "Naturezas.zip")
    if resposta.status != 200:
        raise ListagemInvalida(f"Naturezas.zip devolveu {resposta.status}")
    naturezas = ler_naturezas(resposta.corpo)

    grupos = resumir_arquivos(arquivos)
    necessarios = [g for g in grupos if g["uso"].startswith("cruzamento")]
    gravar("m14_arquivos_do_cnpj", __doc__.splitlines()[0], m, {
        "tipo": "listagem do compartilhamento (contagem) e leitura de uma tabela de 1,6 KB; as bases não foram baixadas",
        "endereco_inicial": RAIZ_RECEITA,
        "redireciona_para": inicial.url,
        "pasta_webdav": endereco_webdav(token, caminho),
        "meses_publicados": {"quantidade": len(meses), "primeiro": meses[0], "ultimo": meses[-1]},
        "outros_itens_da_pasta": [{k: e[k] for k in ("nome", "pasta", "bytes", "modificado_em")}
                                  for e in entradas if not (e["pasta"] and _MES.fullmatch(e["nome"]))],
        "mes_mais_recente": {"pasta": mes["nome"], "bytes": mes["bytes"], "modificado_em": mes["modificado_em"],
                             "arquivos": len(arquivos)},
        "soma_de_verificacao_publicada": sum(1 for a in arquivos if a["soma"]),
        "grupos": grupos,
        "bytes_para_o_cruzamento": sum(g["bytes"] for g in necessarios),
        "arquivos": [{k: a[k] for k in ("nome", "bytes", "modificado_em", "etag")} for a in arquivos],
        "naturezas_juridicas": {"quantidade": len(naturezas), "uma_pessoa_so": naturezas_com_nome_de_pessoa(naturezas),
                                "tabela": naturezas},
    })


if __name__ == "__main__":
    main()
