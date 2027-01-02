"""Medição 14: onde estão os arquivos abertos do CNPJ da Receita Federal e o que eles pesam.

Primeiro passo da fase 1. O cruzamento com o cadastro do CNPJ decide quem é empresário individual
ou MEI, e só depois dele o site pode exibir nome de fornecedor. Este script não baixa as bases:
segue o endereço da Receita até o compartilhamento de arquivos, lista as pastas por WebDAV
(PROPFIND), grava nome, tamanho e data de cada arquivo do mês mais recente e lê duas tabelas
pequenas: naturezas jurídicas (1,6 KB) e qualificações de sócio (980 bytes).

A listagem é texto vindo de fora: o XML passa primeiro pelo expat, que recusa declaração de tipo
(DTD) ou de entidade em qualquer codificação, e nomes de pasta e arquivo só entram no resultado se
forem nomes simples.

Rodar: python -m investigacao.m14_arquivos_do_cnpj
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
import urllib.parse
import zipfile
import zlib
import xml.etree.ElementTree as ET
from datetime import timezone
from email.utils import parsedate_to_datetime
from xml.parsers import expat

from investigacao.arquivos_cnpj import normalizar_etag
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
_CODIGO = re.compile(r"[0-9]{1,4}")
LIMITE_TABELA = 1_000_000
USO = {
    "Empresas": "cruzamento: natureza jurídica de cada CNPJ básico",
    "Simples": "cruzamento: opção pelo MEI",
    "Naturezas": "cruzamento: nome de cada código de natureza jurídica",
    "Qualificacoes": "cruzamento: quais qualificações do quadro de sócios são de sócio",
    "Estabelecimentos": "não usado na fase 1: endereço e situação de cada estabelecimento",
    "Socios": "cruzamento: número e tipo de sócio por CNPJ básico, lido em fluxo, sem gravar nome nem documento",
}
USO_PADRAO = "não usado na fase 1: tabela auxiliar"


class ListagemInvalida(ErroDeColeta):
    """A resposta do PROPFIND não tem a forma esperada."""


class ReceitaForaDoAr(ListagemInvalida):
    """O servidor não respondeu, ou respondeu com erro dele, mesmo depois das novas tentativas. Repetir mais tarde pode resolver."""


def token_do_compartilhamento(url: str) -> str:
    """O identificador do compartilhamento público, tirado do endereço final do redirecionamento."""
    achado = _TOKEN.fullmatch(urllib.parse.urlsplit(url).path)
    if not achado:
        raise ListagemInvalida(f"Endereço sem identificador de compartilhamento: {url!r}")
    return achado.group(1)


def conferir_no_ar(resposta, onde: str):
    """A própria resposta, ou ReceitaForaDoAr: 0 é falha de rede, e de 500 em diante o erro é do servidor."""
    if resposta.status == 0 or resposta.status >= 500:
        raise ReceitaForaDoAr(f"{onde}: " + (f"a Receita respondeu {resposta.status}" if resposta.status else "a conexão falhou"))
    return resposta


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


def _recusar_declaracoes(corpo: bytes) -> None:
    """Lê o XML com o expat e para na primeira declaração de tipo (DTD) ou de entidade.

    O expat decodifica o documento antes de chamar os manipuladores, então a recusa vale em UTF-8,
    UTF-16 ou outra codificação que ele aceite. Uma busca nos bytes deixaria passar o UTF-16.
    """
    def recusar(*_):
        raise ListagemInvalida("Listagem com declaração de tipo ou entidade")

    leitor = expat.ParserCreate()
    leitor.StartDoctypeDeclHandler = recusar
    leitor.EntityDeclHandler = recusar
    try:
        leitor.Parse(corpo, True)
    except expat.ExpatError as erro:
        raise ListagemInvalida(f"XML ilegível: {erro}") from erro


def ler_listagem(corpo: bytes, pasta: str) -> list[dict]:
    """Entradas de uma resposta 207 de PROPFIND com profundidade 1, sem a própria pasta.

    `pasta` é o caminho da pasta pedida, como em `endereco_webdav`. Cada entrada traz nome,
    se é pasta, tamanho em bytes, data de modificação em UTC, etag e soma de verificação.
    O etag forte sai sem aspas; o fraco, como `W/"..."`.
    """
    _recusar_declaracoes(corpo)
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
        # O servidor pode repartir as propriedades achadas entre vários propstat com status 200.
        props = [prop for propstat in resposta.findall("d:propstat", NS)
                 if (_texto(propstat, "d:status") or "").split(" ")[1:2] == ["200"]
                 and (prop := propstat.find("d:prop", NS)) is not None]
        if not props:
            raise ListagemInvalida(f"Entrada sem propriedades: {resto!r}")

        def propriedade(caminho: str):
            return next((valor for prop in props if (valor := _texto(prop, caminho))), None)

        tamanho = propriedade("d:getcontentlength") or propriedade("oc:size")
        entradas.append({
            "nome": resto,
            "pasta": any(prop.find("d:resourcetype/d:collection", NS) is not None for prop in props),
            "bytes": int(tamanho) if tamanho and tamanho.isdigit() else None,
            "modificado_em": _data_utc(propriedade("d:getlastmodified"), resto),
            "etag": normalizar_etag(propriedade("d:getetag")),
            "soma": propriedade("oc:checksums/oc:checksum"),
        })
    return sorted(entradas, key=lambda entrada: entrada["nome"])


def _data_utc(data: str | None, nome: str) -> str | None:
    """Data HTTP convertida para UTC. Data sem fuso horário é recusada: não dá para saber a hora certa."""
    if not data:
        return None
    try:
        momento = parsedate_to_datetime(data)
    except (TypeError, ValueError) as erro:
        raise ListagemInvalida(f"Data ilegível em {nome!r}: {data[:60]!r}") from erro
    if momento.tzinfo is None:
        raise ListagemInvalida(f"Data sem fuso horário em {nome!r}: {data[:60]!r}")
    return momento.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def listar(m: Medicao, token: str, caminho: str = "") -> list[dict]:
    endereco = endereco_webdav(token, caminho)
    resposta = m.obter(endereco, metodo="PROPFIND", cabecalhos={"Depth": "1", "Content-Type": "application/xml"},
                       corpo=CORPO_PROPFIND)
    conferir_no_ar(resposta, f"PROPFIND em {caminho or '/'}")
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


def ler_tabela(corpo: bytes, nome: str) -> list[dict]:
    """Tabela auxiliar da Receita (código e descrição): um zip com um único CSV, separado por ponto e
    vírgula, em latin-1. `nome` é o nome do arquivo, usado nas mensagens.

    O tamanho declarado no zip pode ser falso, então a leitura para em LIMITE_TABELA + 1 bytes. Zip
    corrompido, compressão que não seja STORED nem DEFLATED, CRC errado, membro cifrado ou CSV ilegível viram
    ListagemInvalida.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(corpo)) as arquivo:
            membros = arquivo.infolist()
            conteudo = None
            if len(membros) == 1 and membros[0].file_size <= LIMITE_TABELA:
                if membros[0].compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ListagemInvalida(f"{nome} ilegível: método de compressão fora do padrão")
                with arquivo.open(membros[0]) as membro:
                    conteudo = membro.read(LIMITE_TABELA + 1)
    except (zipfile.BadZipFile, zlib.error, RuntimeError, NotImplementedError, EOFError) as erro:
        raise ListagemInvalida(f"{nome} ilegível: {type(erro).__name__}: {str(erro)[:120]}") from erro
    if conteudo is None or len(conteudo) > LIMITE_TABELA:
        raise ListagemInvalida(f"{nome} fora do esperado: {[(m.filename[:60], m.file_size) for m in membros][:5]}")
    texto = conteudo.decode("latin-1")
    linhas = []
    try:
        for celulas in csv.reader(io.StringIO(texto), delimiter=";", quotechar='"'):
            if not celulas:
                continue
            if len(celulas) != 2 or not _CODIGO.fullmatch(celulas[0].strip()):
                raise ListagemInvalida(f"Linha fora do padrão em {nome}: {celulas[0][:20]!r}, {len(celulas)} colunas")
            linhas.append({"codigo": celulas[0].strip(), "descricao": celulas[1].strip()})
    except csv.Error as erro:
        raise ListagemInvalida(f"{nome} ilegível na linha {len(linhas) + 1}: {str(erro)[:120]}") from None
    if not linhas:
        raise ListagemInvalida(f"{nome} sem nenhuma linha")
    if len({linha["codigo"] for linha in linhas}) != len(linhas):
        raise ListagemInvalida(f"{nome} com código repetido")
    return linhas


def ler_naturezas(corpo: bytes) -> list[dict]:
    return ler_tabela(corpo, "Naturezas.zip")


def ler_qualificacoes(corpo: bytes) -> list[dict]:
    return ler_tabela(corpo, "Qualificacoes.zip")


def naturezas_com_nome_de_pessoa(naturezas: list[dict]) -> list[dict]:
    """Naturezas cuja descrição indica uma pessoa só: individual, unipessoal, pessoa física ou candidato.

    É um filtro de leitura para a decisão de mascaramento, não a regra em si. A sociedade limitada
    unipessoal, por exemplo, não tem código próprio e fica dentro de "Sociedade Empresária Limitada".
    """
    return [n for n in naturezas
            if re.search(r"individual|unipessoal|pessoa fisica|candidato", sem_acentos(n["descricao"]), re.IGNORECASE)]


def qualificacoes_de_socio(qualificacoes: list[dict]) -> list[dict]:
    """Qualificações do quadro de sócios que são de sócio: a descrição fala em sócio ou em titular.

    Administrador, diretor, procurador, presidente, conselheiro e as demais ficam de fora. Ficar de
    fora só pode diminuir a contagem de sócios, e uma contagem menor mascara mais, nunca menos.
    """
    return [q for q in qualificacoes
            if re.search(r"\bsocio|^titular\b", sem_acentos(q["descricao"]), re.IGNORECASE)]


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
    resposta = m.obter(pasta_do_mes + "Qualificacoes.zip")
    if resposta.status != 200:
        raise ListagemInvalida(f"Qualificacoes.zip devolveu {resposta.status}")
    qualificacoes = ler_qualificacoes(resposta.corpo)

    grupos = resumir_arquivos(arquivos)
    necessarios = [g for g in grupos if g["uso"].startswith("cruzamento")]
    gravar("m14_arquivos_do_cnpj", __doc__.splitlines()[0], m, {
        "tipo": "listagem do compartilhamento (contagem) e leitura de duas tabelas de 1,6 KB e 980 bytes; as bases não foram baixadas",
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
        "qualificacoes": {"quantidade": len(qualificacoes), "de_socio": qualificacoes_de_socio(qualificacoes),
                          "tabela": qualificacoes},
    })


if __name__ == "__main__":
    main()
