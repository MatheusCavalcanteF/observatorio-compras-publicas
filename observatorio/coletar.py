"""Coleta retomável da pesquisa de preços do Compras.gov.br e anexos de versão com o acervo mascarado.

Coleta
------
O pedido é uma lista de classes, de PDMs e de códigos de catálogo. Cada classe vira a lista dos PDMs
ativos dela, tirada do catálogo de materiais da mesma API. Tudo fica numa pasta fora do Git:

- `estado.json`: o pedido e os PDMs de cada classe;
- `consultas/<consulta>.jsonl`: registros brutos, um por linha, na ordem da fonte. Têm CPF e nome de
  pessoa física, então nunca saem da máquina que coletou;
- `consultas/<consulta>.json`: checkpoint, com o total que a fonte informou e, por página, quantos
  registros, quantos bytes, o SHA-256 e a hora UTC;
- `execucoes/<n>/`: contagem de requisições e registro de chamadas de cada execução.

Uma página só entra no checkpoint depois de passar inteira pelo contrato de `precos.py`. Rodar de novo
na mesma pasta retoma da página seguinte e pula o que já terminou. Se o total muda no meio de uma
consulta, ou um registro aparece em duas páginas, as páginas andaram: a consulta recomeça do início.

O intervalo, as novas tentativas e a parada em bloqueio são os de `investigacao/coleta.py`. O teto do
catálogo de fontes vale para cada execução, e a carga grande se divide em várias. Depois de um
bloqueio da fonte, a pasta só volta a coletar com --depois-de-bloqueio. Uma execução por vez na pasta.

Avisos e mensagens de erro trazem código, página e contagem, nunca o conteúdo de um registro.

`comparar` põe a coleta ao lado de uma versão anterior: para cada classe que as duas têm, quantos registros a fonte informou
em cada vez. Compras entram todo dia e quase nunca saem, então uma classe que encolhe mais que QUEDA_MAXIMA indica resposta
incompleta ou material que a fonte desativou. O comando para, e quem dispara confere antes de trocar o que está no ar.

Anexos de versão
----------------
Entre uma publicação e outra, o acervo tratado fica em anexos de versão do GitHub. `preparar_release`
separa os Parquet já mascarados, o manifesto, a conciliação e o histórico de novidades, com um índice de tamanhos e SHA-256.
Anexo não tem pasta, então a classe e o ano vão no nome do arquivo. Dois anexos só existem na versão: o
que a rodada seguinte precisa para manter as classes já publicadas (`acervo.py`). `verificar_release` confere
uma pasta baixada sem precisar dos dados brutos. Ela diz se os arquivos estão íntegros e coerentes entre si,
não quem os publicou.

Com --base-release, a versão nova junta as classes desta coleta com as que ela não pediu, tiradas dos anexos de
uma versão anterior. A pasta dela passa por `verificar_release` antes de qualquer leitura.

`preparar-release` refaz o tratamento e confere que os Parquet do site são os dele, linha por linha. Uma opção
diferente da geração, como faltar --retiradas, para ali.

Rodar: python -m observatorio.coletar coletar --classe 7510 [--pdm N ...] [--codigo N ...]
       python -m observatorio.coletar comparar --base-release <pasta>
       python -m observatorio.gerar --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11
       python -m observatorio.coletar preparar-release --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11
       python -m observatorio.coletar verificar-release build/release
Para somar a uma versão anterior já baixada, --base-release <pasta> na geração e em preparar-release. Com pedidos de
retirada, --retiradas <arquivo> nas duas.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pyarrow as pa

from investigacao import coleta
from investigacao import privacidade as p
from investigacao.coleta import Coletor, transporte_em_fluxo_urllib, transporte_urllib
from investigacao.comum import PDM, PRECO_MATERIAL
from investigacao.m05_precos import CriterioDesconhecido
from investigacao.m15_cruzamento_do_cnpj import MedicaoInterrompida
from observatorio import acervo, exportar, fornecedores, novidades, perfil_fornecedor, precos, retiradas
from observatorio.acervo import AcumuloInvalido, ReleaseInvalido, _natural

VERSAO = 1
VERSAO_DO_INDICE = 2  # a 1 não tinha os anexos de acervo.py
RAIZ = Path(__file__).resolve().parent.parent
PASTA = RAIZ / "dados" / "coleta_fase1"
PASTAS_DA_INVESTIGACAO = ("cache", "cnpj", "derivado")
TAMANHO_DA_PAGINA = 500
REINICIOS_POR_CONSULTA = 2
QUEDA_MAXIMA = 5  # por cento dos registros de uma classe, de uma versão para a coleta seguinte
DOMINIO = "dadosabertos.compras.gov.br"

SITE = RAIZ / "build" / "fase1"
RELEASE = RAIZ / "build" / "release"
INDICE = "release-manifesto.json"
MANIFESTO = "dados/manifesto.json"
CONCILIACAO = "dados/conciliacao.json"
NOVIDADES = "dados/novidades.json"  # versão antiga não tem
SO_NA_VERSAO = {f"acervo/{nome}": nome for nome in (acervo.CLASSES, acervo.COMPLEMENTO)}  # não existem no site
# Limites dos anexos de versão do GitHub, lidos em 26/11/2026 (docs/plano.md).
ANEXOS_POR_VERSAO = 1000
BYTES_POR_ANEXO = 2 * 1024**3

SAIDA_ERRO = 1
SAIDA_RETOMAVEL = 3  # parou no meio; o mesmo comando continua

# Campos que o tratamento lê. Um deles faltar é mudança da fonte, e não campo vazio.
CAMPOS = frozenset("""
    idItemCompra idCompraItem codigoItemCatalogo descricaoItem codigoPdm nomePdm codigoClasse nomeClasse dataCompra
    precoUnitario quantidade siglaUnidadeFornecimento capacidadeUnidadeFornecimento siglaUnidadeMedida estado
    codigoMunicipio municipio codigoUasg nomeUasg codigoOrgao esfera poder marca criterioJulgamento
    percentualMaiorDesconto niFornecedor nomeFornecedor dataHoraAtualizacaoItem
""".split())

_PARQUET = re.compile(r"dados/parquet/(classe-[0-9]{1,10})/([0-9]{4}|sem-data)\.parquet")


class PedidoInvalido(ValueError):
    """Pasta, código ou teto que a coleta não aceita."""


class RespostaInesperada(coleta.ErroDeColeta):
    """A fonte não respondeu 200, mesmo depois das novas tentativas."""


class FonteMudou(coleta.ErroDeColeta):
    """O resultado de uma consulta continua mudando enquanto ela é lida."""


class ColetaIncompleta(RuntimeError):
    """A pasta não tem uma coleta terminada."""


class ColetaCorrompida(RuntimeError):
    """O que está na pasta não bate com o checkpoint."""


class QuedaGrande(RuntimeError):
    """Uma classe voltou da fonte com bem menos registros do que a versão anterior tem."""


class _PaginasAndaram(Exception):
    """As páginas já lidas não valem mais; a consulta precisa recomeçar."""


def _recusar(mensagem: str, erro: type[Exception] = precos.ContratoInvalido):
    raise erro(mensagem) from None  # a causa pode citar o conteúdo do registro


def _gravar_inteiro(caminho: Path, conteudo) -> None:
    """Grava o JSON ao lado e troca: uma queda no meio deixa o arquivo anterior."""
    provisorio = caminho.with_suffix(".tmp")
    try:
        exportar.gravar_json(provisorio, conteudo)
        provisorio.replace(caminho)
    finally:
        provisorio.unlink(missing_ok=True)


# ---------- pasta e cliente ----------

def _conferir_pasta(pasta: Path) -> Path:
    """Dentro do repositório, a coleta só vai para `dados/`, que é fora do Git, e não para o que a investigação guardou."""
    pasta = Path(pasta).resolve()
    if pasta.is_relative_to(RAIZ):
        partes = pasta.relative_to(RAIZ).parts
        if len(partes) < 2 or partes[0] != "dados" or partes[1] in PASTAS_DA_INVESTIGACAO:
            raise PedidoInvalido("A pasta da coleta precisa ficar em dados/, fora de " + ", ".join(PASTAS_DA_INVESTIGACAO)
                                 + ", ou fora do repositório")
    return pasta


def _contas(pasta: Path, dominio: str = DOMINIO) -> list[dict]:
    """A contagem de requisições de cada execução, em ordem."""
    return [json.loads(caminho.read_text(encoding="utf-8"))
            for caminho in sorted((pasta / "execucoes").glob(f"*/_orcamento/{dominio}.json"))]


def conferir_teto(dominio: str, teto: int | None) -> None:
    """O teto de uma execução pode ser menor que o da fonte no catálogo, nunca maior. None é o do catálogo."""
    do_catalogo = coleta.carregar_catalogo()["fontes"][dominio]["teto"]
    if teto is not None and (not _natural(teto) or not 0 < teto <= do_catalogo):
        raise PedidoInvalido(f"O teto de requisições por execução vai de 1 a {do_catalogo}, o do catálogo de fontes")


def cliente_da_execucao(pasta: Path, dominio: str, teto: int | None = None, transporte=None, transporte_em_fluxo=None,
                        dormir=None, depois_de_bloqueio: bool = False) -> Coletor:
    """Cliente de uma execução numa fonte, com contagem própria dentro de `pasta`, que quem chama já conferiu.

    Ele não lê nem grava o cache da investigação e não guarda cópia das respostas.
    """
    conferir_teto(dominio, teto)
    catalogo = coleta.carregar_catalogo()
    if teto is not None:
        catalogo["fontes"][dominio]["teto"] = teto
    contas = _contas(pasta, dominio)
    if contas and contas[-1]["parada"] and not depois_de_bloqueio:
        raise coleta.FonteBloqueada(f"A fonte bloqueou a última execução desta pasta ({dominio}). Confira se ela voltou a "
                                    "aceitar pedidos e só então use --depois-de-bloqueio")
    anteriores = [int(execucao.name) for execucao in (pasta / "execucoes").glob("[0-9]*")]
    return Coletor(catalogo=catalogo, pasta_cache=pasta / "execucoes" / f"{max(anteriores, default=0) + 1:04d}",
                   transporte=transporte or transporte_urllib, dormir=dormir or time.sleep, guardar_respostas=False,
                   transporte_em_fluxo=transporte_em_fluxo or transporte_em_fluxo_urllib)


def novo_coletor(pasta: Path = PASTA, teto: int | None = None, transporte=None, dormir=None,
                 depois_de_bloqueio: bool = False) -> Coletor:
    """Cliente de uma execução da coleta. A página aceita já fica no JSONL, e uma resposta velha não
    pode se misturar com a coleta nova."""
    return cliente_da_execucao(_conferir_pasta(pasta), DOMINIO, teto, transporte, dormir=dormir,
                               depois_de_bloqueio=depois_de_bloqueio)


# ---------- respostas da fonte ----------

def _pedir(coletor: Coletor, base: str, parametros: dict, pagina: int, onde: str) -> tuple[list, int, str]:
    """Uma página: os resultados, o total de registros da consulta e a hora da resposta. Fora do formato, para."""
    resposta = coletor.obter(base, {**parametros, "pagina": pagina, "tamanhoPagina": TAMANHO_DA_PAGINA}, usar_cache=False)
    if pagina > 1 and resposta.status in (400, 404, 422):
        raise _PaginasAndaram  # a página existia quando a primeira foi lida
    if resposta.status != 200:
        raise RespostaInesperada(f"{onde}: " + (f"a fonte respondeu {resposta.status}" if resposta.status else "a conexão falhou"))
    try:
        corpo = json.loads(resposta.corpo.decode("utf-8"), parse_constant=lambda nome: _recusar(nome, ValueError))
    except (ValueError, RecursionError):
        _recusar(f"{onde}: a resposta não é um JSON válido")
    if not isinstance(corpo, dict) or not isinstance(corpo.get("resultado"), list) \
            or not _natural(corpo.get("totalRegistros")) or not _natural(corpo.get("totalPaginas")):
        _recusar(f"{onde}: a resposta não tem resultado, totalRegistros e totalPaginas na forma conhecida")
    resultado, total = corpo["resultado"], corpo["totalRegistros"]
    if corpo["totalPaginas"] != -(-total // TAMANHO_DA_PAGINA):
        _recusar(f"{onde}: {corpo['totalPaginas']} páginas não correspondem a {total} registros")
    esperados = _registros_na_pagina(total, TAMANHO_DA_PAGINA, pagina)
    if len(resultado) != esperados:
        _recusar(f"{onde}: vieram {len(resultado)} registros e eram {esperados}")
    return resultado, total, resposta.coletado_em


def _registros_na_pagina(total: int, tamanho: int, pagina: int) -> int:
    return max(0, min(tamanho, total - tamanho * (pagina - 1)))


# ---------- consultas ----------

@dataclass(frozen=True, order=True)
class Consulta:
    """Uma consulta à pesquisa de preços: tudo de um PDM ou tudo de um código de item."""
    tipo: str
    codigo: int

    @property
    def nome(self) -> str:
        return f"{'pdm' if self.tipo == 'codigoPdm' else 'codigo'}-{self.codigo}"

    def bruto(self, pasta: Path) -> Path:
        return pasta / "consultas" / f"{self.nome}.jsonl"

    def ponto(self, pasta: Path) -> Path:
        return pasta / "consultas" / f"{self.nome}.json"


def _conferir_registro(registro, consulta: Consulta, onde: str) -> bytes:
    """A linha do JSONL, se o registro passa pelo contrato de `precos.py` e é da consulta pedida."""
    if not isinstance(registro, dict):
        _recusar(f"{onde}: não é um registro")
    faltam = CAMPOS - registro.keys()
    if faltam:
        _recusar(f"{onde}: a fonte não mandou {', '.join(sorted(faltam))}")
    if not _natural(registro["idItemCompra"]):
        _recusar(f"{onde}: idItemCompra não é um inteiro sem sinal")
    try:
        linha = precos.normalizar(registro)
    except CriterioDesconhecido:
        valor = registro["criterioJulgamento"]
        mostra = f" ({valor!r})" if isinstance(valor, str) and len(valor) <= 2 else ""  # texto longo pode ser outra coluna
        _recusar(f"{onde}: criterioJulgamento fora da lista conhecida{mostra}. Confira na fonte o que ele significa e atualize "
                 "as listas em investigacao/m05_precos.py antes de seguir", CriterioDesconhecido)
    except precos.ContratoInvalido as erro:
        _recusar(f"{onde}: {erro}")  # a mensagem traz a chave, que é um inteiro, e o nome do campo
    if str(consulta.codigo) != (linha["pdm"] if consulta.tipo == "codigoPdm" else str(linha["codigo"])):
        _recusar(f"{onde}: o registro é de outra consulta")
    try:
        return json.dumps(registro, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
    except ValueError:
        _recusar(f"{onde}: há texto ou número que não dá para gravar")


def _ler_objeto(caminho: Path, erro: type[Exception], nome: str) -> dict:
    try:
        conteudo = json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _recusar(f"{nome} não pôde ser lido", erro)
    if not isinstance(conteudo, dict):
        _recusar(f"{nome} não tem o formato esperado", erro)
    return conteudo


def _ler_ponto(pasta: Path, consulta: Consulta) -> dict | None:
    """O checkpoint da consulta, conferido; None se ela ainda não começou."""
    caminho = consulta.ponto(pasta)
    if not caminho.exists():
        return None
    ponto = _ler_objeto(caminho, ColetaCorrompida, f"O checkpoint de {consulta.nome}")
    try:
        total, tamanho, paginas = ponto["total"], ponto["tamanho_da_pagina"], ponto["paginas"]
        certo = (type(ponto["versao"]) is int and ponto["versao"] == VERSAO
                 and (ponto["tipo"], ponto["codigo"]) == (consulta.tipo, consulta.codigo)
                 and _natural(total) and _natural(tamanho) and tamanho > 0 and len(paginas) > 0
                 and all(pagina["pagina"] == i and pagina["registros"] == _registros_na_pagina(total, tamanho, i)
                         and _natural(pagina["bytes"]) and isinstance(pagina["coletada_em"], str)
                         for i, pagina in enumerate(paginas, 1))
                 and ponto["concluida"] is (len(paginas) == max(1, -(-total // tamanho))))
    except (KeyError, TypeError):
        certo = False
    if not certo:
        raise ColetaCorrompida(f"O checkpoint de {consulta.nome} não é coerente. Apague os arquivos dela em consultas/ para "
                               "coletá-la de novo")
    return ponto


def _ler_registros(pasta: Path, consulta: Consulta, ponto: dict, exato: bool) -> list[dict]:
    """Os registros das páginas do checkpoint, com o SHA-256 conferido.

    Com `exato`, o arquivo não pode ter mais nada. Numa retomada pode: é a página que estava sendo
    gravada quando a execução caiu, e a próxima gravação passa por cima.
    """
    try:
        dados = consulta.bruto(pasta).read_bytes()
    except OSError:
        _recusar(f"Falta o arquivo de registros de {consulta.nome}", ColetaCorrompida)
    registros, inicio = [], 0
    for pagina in ponto["paginas"]:
        parte = dados[inicio:inicio + pagina["bytes"]]
        inicio += pagina["bytes"]
        if hashlib.sha256(parte).hexdigest() != pagina["sha256"]:
            raise ColetaCorrompida(f"A página {pagina['pagina']} de {consulta.nome} não bate com o checkpoint. Apague os "
                                   "arquivos dela em consultas/ para coletá-la de novo")
        registros += [json.loads(linha) for linha in parte.split(b"\n") if linha]
    if exato and len(dados) != inicio:
        raise ColetaCorrompida(f"O arquivo de {consulta.nome} tem mais dados do que o checkpoint descreve")
    return registros


def _acrescentar(pasta: Path, consulta: Consulta, ponto: dict, linhas: list[bytes], quando: str) -> None:
    """Grava a página no JSONL e só depois no checkpoint. O que uma queda tiver deixado além dele é sobrescrito."""
    dados = b"".join(linhas)
    bruto = consulta.bruto(pasta)
    bruto.parent.mkdir(parents=True, exist_ok=True)
    with bruto.open("r+b" if bruto.exists() else "wb") as arquivo:
        arquivo.seek(sum(pagina["bytes"] for pagina in ponto["paginas"]))
        arquivo.truncate()
        arquivo.write(dados)
        arquivo.flush()
        os.fsync(arquivo.fileno())
    ponto["paginas"].append({"pagina": len(ponto["paginas"]) + 1, "registros": len(linhas), "bytes": len(dados),
                             "sha256": hashlib.sha256(dados).hexdigest(), "coletada_em": quando})
    ponto["concluida"] = len(ponto["paginas"]) == max(1, -(-ponto["total"] // ponto["tamanho_da_pagina"]))
    _gravar_inteiro(consulta.ponto(pasta), ponto)


def _coletar_consulta(pasta: Path, consulta: Consulta, coletor: Coletor, avisar: Callable[[str], None]) -> None:
    """Lê as páginas que faltam. Se as páginas andaram, recomeça, até REINICIOS_POR_CONSULTA vezes."""
    ponto = _ler_ponto(pasta, consulta)
    if ponto and ponto["concluida"]:
        return
    if ponto and ponto["tamanho_da_pagina"] != TAMANHO_DA_PAGINA:
        ponto = None  # com outro tamanho de página, a contagem de páginas não continua
    vistos = {registro["idItemCompra"] for registro in _ler_registros(pasta, consulta, ponto, exato=False)} if ponto else set()
    reinicios = 0
    while not (ponto and ponto["concluida"]):
        pagina = len(ponto["paginas"]) + 1 if ponto else 1
        onde = f"{consulta.nome}, página {pagina}"
        try:
            registros, total, quando = _pedir(coletor, PRECO_MATERIAL, {"tipo": consulta.tipo, "codigo": consulta.codigo},
                                              pagina, onde)
            if ponto and total != ponto["total"]:
                raise _PaginasAndaram
            linhas = [_conferir_registro(registro, consulta, f"{onde}, registro {i}") for i, registro in enumerate(registros, 1)]
            chaves = {registro["idItemCompra"] for registro in registros}
            if len(chaves) != len(registros) or chaves & vistos:
                raise _PaginasAndaram
        except _PaginasAndaram:
            if reinicios == REINICIOS_POR_CONSULTA:
                raise FonteMudou(f"{consulta.nome}: o resultado mudou durante a leitura {reinicios + 1} vezes seguidas") from None
            reinicios += 1
            avisar(f"{consulta.nome}: o resultado mudou durante a leitura; a consulta recomeça")
            consulta.ponto(pasta).unlink(missing_ok=True)
            ponto, vistos = None, set()
            continue
        if ponto is None:
            ponto = {"versao": VERSAO, "tipo": consulta.tipo, "codigo": consulta.codigo, "tamanho_da_pagina": TAMANHO_DA_PAGINA,
                     "total": total, "paginas": [], "concluida": False}
        _acrescentar(pasta, consulta, ponto, linhas, quando)
        vistos |= chaves
        avisar(f"{onde} de {max(1, -(-total // TAMANHO_DA_PAGINA))}: {len(vistos)} de {total} registros")


# ---------- classes ----------

def _codigo_valido(valor) -> bool:
    return _natural(valor) and valor > 0


def _materiais_da_classe(classe: int, coletor: Coletor) -> dict:
    """PDMs ativos da classe no catálogo. Os inativos ficam de fora e são contados; um deles pode ser pedido com --pdm.

    A classe só entra no estado depois de lida inteira. Se uma página some, o total muda ou um PDM se
    repete, a leitura para com `FonteMudou`, e a retomada lê a classe desde o começo.
    """
    mudou = f"classe {classe}: o catálogo mudou durante a leitura"
    ativos, inativos, primeiro_total, pagina = set(), set(), None, 1
    while True:
        onde = f"classe {classe}, página {pagina}"
        try:
            materiais, total, quando = _pedir(coletor, PDM, {"codigoClasse": classe}, pagina, onde)
        except _PaginasAndaram:
            raise FonteMudou(mudou) from None
        if pagina == 1:
            primeiro_total = total
        elif total != primeiro_total:
            raise FonteMudou(mudou)
        for material in materiais:
            if not isinstance(material, dict) or not _codigo_valido(material.get("codigoPdm")) \
                    or not isinstance(material.get("statusPdm"), bool) or material.get("codigoClasse") != classe:
                _recusar(f"{onde}: há um material fora do formato ou de outra classe")
            (ativos if material["statusPdm"] else inativos).add(material["codigoPdm"])
        if pagina >= -(-total // TAMANHO_DA_PAGINA):
            if len(ativos | inativos) != total:  # repetir um PDM entre páginas quer dizer que outro ficou de fora
                raise FonteMudou(mudou)
            return {"coletada_em": quando, "pdms": sorted(ativos), "inativos_fora": len(inativos)}
        pagina += 1


# ---------- rodada ----------

def _codigos(nome: str, valores) -> set[int]:
    for valor in valores:
        if not _codigo_valido(valor):
            raise PedidoInvalido(f"{nome}: {valor!r} não é um código inteiro acima de zero")
    return set(valores)


def _ler_estado(pasta: Path) -> dict | None:
    if not (pasta / "estado.json").exists():
        return None
    estado = _ler_objeto(pasta / "estado.json", ColetaCorrompida, "O estado da coleta")
    try:
        for nome in ("classes", "pdms", "codigos"):
            _codigos(nome, estado["pedido"][nome])
        for lista in estado["classes"].values():
            _codigos("pdms", lista["pdms"])
        certo = (type(estado["versao"]) is int and estado["versao"] == VERSAO
                 and all(isinstance(lista["coletada_em"], str) for lista in estado["classes"].values()))
    except (KeyError, TypeError, AttributeError, PedidoInvalido):
        certo = False
    if not certo:
        _recusar("O estado da coleta não tem o formato esperado", ColetaCorrompida)
    return estado


def _consultas(estado: dict) -> list[Consulta]:
    pdms = set(estado["pedido"]["pdms"]).union(*(lista["pdms"] for lista in estado["classes"].values()))
    return ([Consulta("codigoPdm", pdm) for pdm in sorted(pdms)]
            + [Consulta("codigoItemCatalogo", codigo) for codigo in sorted(estado["pedido"]["codigos"])])


def coletar(pasta: Path = PASTA, classes=(), pdms=(), codigos=(), coletor: Coletor | None = None,
            avisar: Callable[[str], None] = lambda linha: None) -> dict:
    """Coleta o que falta do pedido e devolve o resumo, só com contagens.

    Numa pasta que já tem coleta, o pedido novo se soma ao anterior, e um pedido vazio só retoma. Quem
    chama trata a interrupção: cada página aceita já está em disco.
    """
    pasta = _conferir_pasta(pasta)
    novo = {"classes": _codigos("classes", classes), "pdms": _codigos("pdms", pdms), "codigos": _codigos("codigos", codigos)}
    estado = _ler_estado(pasta)
    if estado is None:
        if not any(novo.values()):
            raise PedidoInvalido("Diga ao menos uma classe, um PDM ou um código para começar uma coleta")
        estado = {"versao": VERSAO, "iniciada_em": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "pedido": {nome: [] for nome in novo}, "classes": {}}
    estado["pedido"] = {nome: sorted(novo[nome].union(estado["pedido"][nome])) for nome in novo}
    pasta.mkdir(parents=True, exist_ok=True)
    _gravar_inteiro(pasta / "estado.json", estado)
    coletor = coletor or novo_coletor(pasta)

    for classe in estado["pedido"]["classes"]:
        if str(classe) not in estado["classes"]:
            lista = _materiais_da_classe(classe, coletor)
            estado["classes"][str(classe)] = lista
            _gravar_inteiro(pasta / "estado.json", estado)
            avisar(f"classe {classe}: {len(lista['pdms'])} PDMs ativos; {lista['inativos_fora']} inativos ficam de fora")
    for consulta in _consultas(estado):
        _coletar_consulta(pasta, consulta, coletor, avisar)
    return resumo_da_coleta(pasta)


def resumo_da_coleta(pasta: Path) -> dict:
    """Contagens da pasta. `registros` conta linhas lidas: o mesmo registro em duas consultas conta duas vezes.

    O início e o fim contam também a leitura da lista de materiais: uma classe sem PDM ativo não tem consulta nenhuma.
    """
    estado = _ler_estado(pasta)
    if estado is None:
        raise ColetaIncompleta("A pasta não tem uma coleta")
    consultas = _consultas(estado)
    pontos = [ponto for consulta in consultas if (ponto := _ler_ponto(pasta, consulta))]
    datas = [*(lista["coletada_em"] for lista in estado["classes"].values()),
             *(pagina["coletada_em"] for ponto in pontos for pagina in ponto["paginas"])]
    concluidas = sum(1 for ponto in pontos if ponto["concluida"])
    sem_lista = [classe for classe in estado["pedido"]["classes"] if str(classe) not in estado["classes"]]
    return {
        "concluida": not sem_lista and concluidas == len(consultas), "classes_sem_lista": len(sem_lista),
        "classes": {classe: {"pdms": len(lista["pdms"]), "inativos_fora": lista["inativos_fora"]}
                    for classe, lista in estado["classes"].items()},
        "consultas": len(consultas), "consultas_concluidas": concluidas,
        "consultas_sem_registro": sum(1 for ponto in pontos if ponto["concluida"] and ponto["total"] == 0),
        "paginas": sum(len(ponto["paginas"]) for ponto in pontos),
        "registros": sum(pagina["registros"] for ponto in pontos for pagina in ponto["paginas"]),
        "requisicoes": sum(conta["requisicoes"] for conta in _contas(pasta)),
        "coleta_inicio": min(datas, default=None), "coleta_fim": max(datas, default=None)}


def carregar_carga(pasta: Path, permitir_vazia: bool = False) -> exportar.Carga:
    """A coleta pronta, conferida byte a byte com os checkpoints, na forma que a geração usa. Não usa a rede.

    Sem nenhum registro, ela só serve com `permitir_vazia`, para somar a uma versão anterior: a classe pedida que voltou
    vazia sai do acervo, e as outras ficam. Quem recusa o acervo que ficaria vazio é `acervo.conferir_sobra`.
    """
    pasta = Path(pasta)
    resumo = resumo_da_coleta(pasta)
    if resumo["classes_sem_lista"]:
        raise ColetaIncompleta(f"Falta a lista de materiais de {resumo['classes_sem_lista']} classe(s): rode a coleta de novo")
    if not resumo["concluida"]:
        raise ColetaIncompleta(f"A coleta terminou {resumo['consultas_concluidas']} de {resumo['consultas']} consultas: rode a "
                               "coleta de novo para retomar")
    if not resumo["registros"] and not permitir_vazia:
        raise ColetaIncompleta("A coleta terminou, mas não trouxe nenhum registro")
    lotes, totais = [], {"codigoPdm": {}, "codigoItemCatalogo": {}}
    for consulta in _consultas(_ler_estado(pasta)):
        ponto = _ler_ponto(pasta, consulta)
        lotes.append(_ler_registros(pasta, consulta, ponto, exato=True))
        totais[consulta.tipo][consulta.codigo] = ponto["total"]
    return exportar.Carga(lotes=lotes, coleta_inicio=resumo["coleta_inicio"], coleta_fim=resumo["coleta_fim"],
                          totais_por_pdm={str(pdm): total for pdm, total in totais["codigoPdm"].items()},
                          totais_por_codigo=totais["codigoItemCatalogo"],
                          classes=frozenset(_ler_estado(pasta)["pedido"]["classes"]))


def comparar(pasta: Path, pasta_release: Path) -> dict[int, dict[str, int]]:
    """Registros que a fonte informou, antes e agora, de cada classe que a coleta pediu e a versão anterior tem. QuedaGrande se
    alguma encolheu mais que o limite, com todas as que encolheram na mensagem."""
    estado = _ler_estado(pasta)
    if estado is None or not resumo_da_coleta(pasta)["concluida"]:
        raise ColetaIncompleta("A coleta não terminou: rode a coleta de novo para retomar antes de comparar")
    origens, _ = acervo._ler_classes(_ler_objeto(Path(pasta_release) / acervo.CLASSES, ReleaseInvalido, acervo.CLASSES))
    contagens = {}
    for classe, lista in estado["classes"].items():
        antes = sum(origens[int(classe)].totais_por_pdm.values()) if int(classe) in origens else 0
        if antes:  # classe nova, ou que a versão anterior só tem por código, não tem com o que comparar
            contagens[int(classe)] = {"antes": antes, "agora": sum(_ler_ponto(pasta, Consulta("codigoPdm", pdm))["total"]
                                                                   for pdm in lista["pdms"])}
    quedas = [f"{classe}, de {c['antes']} para {c['agora']}" for classe, c in sorted(contagens.items())
              if c["agora"] * 100 < c["antes"] * (100 - QUEDA_MAXIMA)]
    if quedas:
        raise QuedaGrande(f"Classe com queda de mais de {QUEDA_MAXIMA}% nos registros: {'; '.join(quedas)}. Confira na fonte se eles "
                          "saíram mesmo antes de trocar a versão anterior")
    return contagens


# ---------- anexos de versão ----------

def conferir_destino(destino: Path, erro: type[Exception]) -> Path:
    """O caminho real de uma pasta que vai ser trocada inteira, ou `erro` se a troca atingiria outra coisa.

    O link é recusado antes de o caminho ser resolvido, senão a troca seria na pasta para onde ele aponta. A junção do Windows
    faz o mesmo que um link, e `is_symlink` não a reconhece.
    """
    destino = Path(destino)
    if destino.is_symlink() or destino.is_junction():
        raise erro(f"{destino} é um link para outro lugar; escolha uma pasta de verdade")
    real = destino.resolve()
    if not real.name or real == real.parent:
        raise erro(f"{real} é a raiz do disco; escolha uma pasta dentro dela")
    if any(protegida.resolve().is_relative_to(real) for protegida in (RAIZ, RAIZ / "dados")):
        raise erro(f"{real} contém o repositório ou os dados dele; escolha outra pasta")
    return real


def _nome_do_anexo(origem) -> str:
    """Nome sem pasta de um anexo. Só os arquivos já mascarados têm um."""
    if origem in (MANIFESTO, CONCILIACAO, NOVIDADES):
        return origem.removeprefix("dados/")
    if isinstance(origem, str) and origem in SO_NA_VERSAO:
        return SO_NA_VERSAO[origem]
    partes = _PARQUET.fullmatch(origem) if isinstance(origem, str) else None
    if not partes:
        raise ReleaseInvalido("Há um arquivo que não é Parquet de classe e ano, manifesto, conciliação nem histórico de novidades")
    return f"{partes[1]}-{partes[2]}.parquet"


def _arquivos_declarados(conteudo: dict, chave: str) -> dict[str, dict]:
    """As entradas de um manifesto ou índice por nome, com tamanho e SHA-256 na forma certa."""
    declarados = {}
    try:
        for arquivo in conteudo["arquivos"]:
            if not _natural(arquivo["bytes"]) or not re.fullmatch(r"[0-9a-f]{64}", arquivo["sha256"]):
                raise ValueError
            if arquivo[chave] in declarados:
                raise ValueError
            declarados[arquivo[chave]] = arquivo
    except (KeyError, TypeError, ValueError):
        _recusar("A lista de arquivos está fora do formato ou tem nome repetido", ReleaseInvalido)
    return declarados


def _conferir_arquivo(caminho: Path, declarado: dict) -> None:
    if caminho.stat().st_size != declarado["bytes"] or exportar.sha256(caminho) != declarado["sha256"]:
        raise ReleaseInvalido(f"{caminho.name}: o conteúdo não é o que foi declarado")


def _conferir_fechada(conciliacao: dict) -> None:
    por_pdm = conciliacao.get("por_pdm")
    if conciliacao.get("fechou") is not True or not isinstance(por_pdm, list) or not por_pdm \
            or not all(isinstance(linha, dict) and linha.get("fechou") is True for linha in por_pdm):
        raise exportar.ConciliacaoAberta("A conciliação da geração não está fechada")


def _do_manifesto(manifesto: dict) -> dict[str, dict]:
    """O que o manifesto do site declara e que vai para a versão: os Parquet, a conciliação e o histórico de novidades."""
    return {nome: arquivo for nome, arquivo in _arquivos_declarados(manifesto, "arquivo").items()
            if nome in (CONCILIACAO, NOVIDADES) or str(nome).startswith("dados/parquet/")}


def _novidades_da_versao(pasta: Path) -> tuple[dict, ...]:
    """O histórico que está na pasta de anexos, conferido, ou nenhum, se a versão é de antes dele."""
    caminho = pasta / _nome_do_anexo(NOVIDADES)
    if not caminho.is_file():
        return ()
    try:
        return novidades.conferir(_ler_objeto(caminho, ReleaseInvalido, "O histórico de novidades"))
    except novidades.NovidadesInvalidas as erro:
        _recusar(str(erro), ReleaseInvalido)


def _conferir_novidades(pasta: Path, tratados: exportar.Tratados) -> None:
    """O histórico do site é o da versão anterior mais esta rodada. As séries do IPCA e da ANP não vêm até aqui: delas, vale o que ele diz."""
    do_site = _novidades_da_versao(pasta)
    esperado = novidades.acumular(novidades.entrada(tratados, do_site[0].get("ipca"), do_site[0].get("anp")),
                                  tratados.anterior.novidades if tratados.anterior else ())
    if list(do_site) != esperado["entradas"]:
        raise ReleaseInvalido("O histórico de novidades do site não é o desta rodada com a versão anterior")


def _conferir_tratamento(pasta: Path, tratados: exportar.Tratados) -> None:
    """Os Parquet do site, já copiados para `pasta`, são os de `tratados`. Com outros pedidos de retirada, eles diferem."""
    partes = exportar.partes_do_parquet(tratados.linhas)
    nomes = {_nome_do_anexo(origem): linhas for origem, linhas in partes.items()}
    if set(nomes) != {caminho.name for caminho in pasta.glob("*.parquet")} - {acervo.COMPLEMENTO} or not all(
            acervo.ler_tabela(pasta / nome, exportar.ESQUEMA).equals(exportar.tabela_do_parquet(linhas))
            for nome, linhas in nomes.items()):
        raise ReleaseInvalido("Os Parquet do site não são os deste tratamento: use as mesmas opções da geração, inclusive --retiradas")


def preparar_release(pasta_site: Path, destino: Path, tratados: exportar.Tratados) -> dict:
    """Separa em `destino` os anexos de uma versão e devolve o índice gravado.

    `tratados` é o que gerou o site: dele saem os dois anexos de `acervo.py` e a guarda da varredura.
    `destino` precisa ser novo ou estar vazio, e não pode ser um link, conter o repositório nem se misturar com
    a pasta do site. A montagem é numa pasta ao lado, e só vira `destino` depois de o SHA-256 bater com o
    manifesto, de a varredura não achar nada, de os Parquet serem os de `tratados` e de `verificar_release`
    aprovar.
    """
    acervo.conferir_retiradas(tratados.anterior, tratados.retiradas)
    pasta_site, destino = Path(pasta_site).resolve(), conferir_destino(destino, ReleaseInvalido)
    if destino.is_relative_to(pasta_site) or pasta_site.is_relative_to(destino):
        raise ReleaseInvalido("O destino não pode ser a pasta do site, ficar dentro dela nem contê-la")
    if destino.exists() and (not destino.is_dir() or any(destino.iterdir())):
        raise ReleaseInvalido("O destino precisa ser uma pasta nova ou vazia")
    manifesto = _ler_objeto(pasta_site / MANIFESTO, ReleaseInvalido, "O manifesto do site")
    _conferir_fechada(_ler_objeto(pasta_site / CONCILIACAO, ReleaseInvalido, "A conciliação do site"))
    declarados = _do_manifesto(manifesto)
    no_site = {caminho.relative_to(pasta_site).as_posix() for caminho in (pasta_site / "dados" / "parquet").rglob("*")
               if caminho.is_file()} | {CONCILIACAO, NOVIDADES}
    if set(declarados) != no_site:
        raise ReleaseInvalido("Os arquivos do site não são os que o manifesto declara")
    anexos = len(declarados) + len(SO_NA_VERSAO) + 2  # mais o manifesto e o índice
    if anexos > ANEXOS_POR_VERSAO:
        raise ReleaseInvalido(f"{anexos} anexos passam do limite de {ANEXOS_POR_VERSAO} por versão")

    nova = destino.with_name(f"{destino.name}.nova-{os.getpid()}")
    nova.mkdir(parents=True)
    try:
        arquivos = []
        acervo.gravar(tratados, nova)
        for origem in sorted([*declarados, MANIFESTO, *SO_NA_VERSAO]):
            copia = nova / _nome_do_anexo(origem)
            if origem not in SO_NA_VERSAO:
                shutil.copyfile(pasta_site / origem, copia)
            if origem in declarados:
                _conferir_arquivo(copia, declarados[origem])
            tamanho = copia.stat().st_size
            if tamanho >= BYTES_POR_ANEXO:
                raise ReleaseInvalido(f"{copia.name}: {tamanho} bytes passam do limite de {BYTES_POR_ANEXO} por anexo")
            arquivos.append({"arquivo": copia.name, "origem": origem, "bytes": tamanho, "sha256": exportar.sha256(copia)})
        indice = {"versao": VERSAO_DO_INDICE, **{campo: manifesto.get(campo) for campo in _PROCEDENCIA}, "arquivos": arquivos}
        exportar.gravar_json(nova / INDICE, indice)
        exportar.varrer(nova, tratados.fornecedores.guarda)
        _conferir_tratamento(nova, tratados)
        _conferir_novidades(nova, tratados)
        verificar_release(nova)
        if destino.exists():
            destino.rmdir()
        nova.replace(destino)
    finally:
        shutil.rmtree(nova, ignore_errors=True)
    return indice


_PROCEDENCIA = ("fonte", "coleta_inicio", "coleta_fim", "cadastro_do_cnpj", "versao_anterior", "registros")
_COLUNAS_CONFERIDAS = ["registro", "codigo", "pdm", "classe", "preco", "quantidade", "unidade", "marca", "criterio",
                       "fornecedor_classe"]


def _conferir_fornecedores(nome: str, tabela: pa.Table) -> set[str]:
    """As invariantes do mascaramento, vistas só no arquivo pronto: nome e CNPJ são de pessoa jurídica confirmada. Devolve os
    CNPJs básicos de quem aparece com nome."""
    combinacoes = set(zip(*(tabela.column(coluna).to_pylist()
                            for coluna in ("fornecedor_classe", "fornecedor_documento", "fornecedor_nome"))))
    for classe, documento, razao_social in combinacoes:
        if classe == p.PESSOA_JURIDICA:
            certo = (isinstance(razao_social, str) and bool(razao_social.strip()) and perfil_fornecedor.codigo_valido(documento)
                     and p.sinal_de_uma_pessoa(nome=razao_social) is None)
        else:
            certo = classe in p.MASCARADOS and documento is None and razao_social is None
        if not certo:
            raise exportar.DadoPessoalNaSaida(f"{nome}: há fornecedor com nome ou documento fora da regra de mascaramento")
    return {documento[:8] for _, documento, _ in combinacoes if documento}


def _conferir_conteudo(pasta: Path, nomes: list[str], conciliacao: dict) -> tuple[int, set[str]]:
    """Relê os Parquet: colunas do esquema, mascaramento, chave única, os valores da conciliação, por PDM, e os dois
    anexos que só existem na versão. Devolve quantos registros há e os CNPJs básicos de quem aparece com nome."""
    linhas, exibidas = [], set()
    for nome in nomes:
        tabela = acervo.ler_tabela(pasta / nome, exportar.ESQUEMA)
        exibidas |= _conferir_fornecedores(nome, tabela)
        linhas += tabela.select(_COLUNAS_CONFERIDAS).to_pylist()
    chaves = [linha["registro"] for linha in linhas]
    somas = exportar._somar((linha["pdm"], linha["preco"], linha["quantidade"]) for linha in linhas)
    try:
        conciliados = {linha["pdm"]: {"registros": linha["registros_gravados"], "valor": Decimal(linha["valor_gravado"]),
                                      "sem_valor": linha["sem_preco_ou_quantidade"]} for linha in conciliacao["por_pdm"]}
    except (KeyError, TypeError, InvalidOperation):
        _recusar("A conciliação está fora do formato", ReleaseInvalido)
    if len(set(chaves)) != len(chaves) or dict(somas) != conciliados:
        raise exportar.ConciliacaoAberta("Os Parquet não somam o que a conciliação declara")
    acervo.conferir(linhas, acervo.ler_tabela(pasta / acervo.COMPLEMENTO, acervo.ESQUEMA),
                    _ler_objeto(pasta / acervo.CLASSES, ReleaseInvalido, acervo.CLASSES))
    return len(chaves), exibidas


def _parquets_de(por_origem: dict[str, dict]) -> list[str]:
    """Os nomes dos Parquet públicos, que são os de classe e ano."""
    return sorted(arquivo["arquivo"] for origem, arquivo in por_origem.items() if _PARQUET.fullmatch(origem))


def verificar_release(pasta_release: Path) -> dict:
    """Confere uma pasta de anexos inteira e devolve o índice. Não precisa dos dados brutos nem da rede.

    Confere que os arquivos são só os declarados, com o tamanho e o SHA-256 do índice e do manifesto; que
    a conciliação está fechada e os Parquet, relidos, somam o que ela diz; que o complemento do acervo descreve os
    mesmos registros; que o histórico de novidades, se houver, tem a forma certa e termina neles; e que nada tem forma de CPF
    nem fornecedor fora da regra de mascaramento.
    """
    pasta = Path(pasta_release)
    indice = _ler_objeto(pasta / INDICE, ReleaseInvalido, f"O índice {INDICE}")
    if type(indice.get("versao")) is not int or indice["versao"] != VERSAO_DO_INDICE:
        raise ReleaseInvalido(f"O índice não é do formato {VERSAO_DO_INDICE}: prepare a versão de novo com o programa atual")
    por_origem = _arquivos_declarados(indice, "origem")
    por_nome = _arquivos_declarados(indice, "arquivo")
    if any(_nome_do_anexo(origem) != arquivo["arquivo"] for origem, arquivo in por_origem.items()):
        raise ReleaseInvalido("O índice tem um nome de arquivo fora do padrão")
    no_disco = {caminho.name for caminho in pasta.iterdir()} - {INDICE}
    if faltam := sorted(set(por_nome) - no_disco):
        raise ReleaseInvalido(f"{len(faltam)} arquivo(s) do índice não estão na pasta: {', '.join(faltam[:5])}")
    if sobram := no_disco - set(por_nome):
        raise ReleaseInvalido(f"A pasta tem {len(sobram)} arquivo(s) ou pasta(s) que o índice não declara")
    for nome, arquivo in por_nome.items():
        if not (pasta / nome).is_file():
            raise ReleaseInvalido(f"{nome} não é um arquivo")
        _conferir_arquivo(pasta / nome, arquivo)

    if not {MANIFESTO, CONCILIACAO, *SO_NA_VERSAO} <= set(por_origem):
        raise ReleaseInvalido("Falta o manifesto, a conciliação ou o complemento do acervo")
    manifesto = _ler_objeto(pasta / _nome_do_anexo(MANIFESTO), ReleaseInvalido, "O manifesto")
    conciliacao = _ler_objeto(pasta / _nome_do_anexo(CONCILIACAO), ReleaseInvalido, "A conciliação")
    _conferir_fechada(conciliacao)
    do_manifesto = {origem: arquivo["sha256"] for origem, arquivo in _do_manifesto(manifesto).items()}
    if do_manifesto != {origem: arquivo["sha256"] for origem, arquivo in por_origem.items()
                        if origem != MANIFESTO and origem not in SO_NA_VERSAO}:
        raise ReleaseInvalido("O índice e o manifesto não descrevem os mesmos arquivos")
    registros, exibidas = _conferir_conteudo(pasta, _parquets_de(por_origem), conciliacao)
    if any(indice.get(campo) != manifesto.get(campo) for campo in _PROCEDENCIA) or indice.get("registros") != registros:
        raise ReleaseInvalido("A procedência ou a contagem de registros do índice não é a do manifesto")
    historico = _novidades_da_versao(pasta)
    if historico and (historico[0]["registros"], historico[0]["materiais"]) != (registros, len(conciliacao["por_pdm"])):
        raise ReleaseInvalido("O histórico de novidades não descreve estes registros")
    exportar.varrer(pasta, fornecedores.Guarda(raizes_exibidas=exibidas))
    return indice


def carregar_base(pasta_release: Path) -> exportar.Anterior:
    """Uma versão anterior na forma que a geração usa. Nada dela é lido antes de `verificar_release` aprovar a pasta."""
    pasta = Path(pasta_release)
    indice = verificar_release(pasta)
    lida = acervo.ler(pasta, _parquets_de(_arquivos_declarados(indice, "origem")),
                      _ler_objeto(pasta / acervo.CLASSES, ReleaseInvalido, acervo.CLASSES),
                      _ler_objeto(pasta / _nome_do_anexo(CONCILIACAO), ReleaseInvalido, "A conciliação"),
                      exportar.sha256(pasta / INDICE))
    return replace(lida, novidades=_novidades_da_versao(pasta))


def feita_com_retiradas(pasta_release: Path) -> bool:
    """O sim ou não que a versão guarda (`acervo.py`), sem ler o resto dela. Na dúvida, sim."""
    return _ler_objeto(Path(pasta_release) / acervo.CLASSES, ReleaseInvalido, acervo.CLASSES).get("retiradas") is not False


# ---------- linha de comando ----------

def _tratados_do_site(site: Path, pasta_da_coleta: Path | None, sem_cadastro: bool, cnpj: Path | None,
                      base: Path | None, arquivo_de_retiradas: Path | None) -> exportar.Tratados:
    """O tratamento refeito com a carga, a versão anterior e as retiradas que geraram o site, conferido pela procedência."""
    from observatorio import gerar  # aqui dentro porque gerar.py também importa este módulo
    pedidos = retiradas.carregar(arquivo_de_retiradas) if arquivo_de_retiradas else retiradas.NENHUMA
    tratados = gerar.tratar(*gerar.entrada(pasta_da_coleta, sem_cadastro, cnpj, base, pedidos), pedidos)
    manifesto = _ler_objeto(site / MANIFESTO, ReleaseInvalido, "O manifesto do site")
    esperado = {**dict.fromkeys(_PROCEDENCIA), **exportar.procedencia(tratados), "registros": len(tratados.linhas)}
    if any(manifesto.get(campo) != valor for campo, valor in esperado.items()):
        raise ReleaseInvalido("O site foi gerado de outra carga, com outro cadastro ou com outra versão anterior; use as mesmas "
                              "opções da geração")
    return tratados


def _comando(opcoes: argparse.Namespace) -> dict:
    if opcoes.comando == "coletar":
        coletor = novo_coletor(opcoes.pasta, teto=opcoes.teto, depois_de_bloqueio=opcoes.depois_de_bloqueio)
        return coletar(opcoes.pasta, opcoes.classe, opcoes.pdm, opcoes.codigo, coletor,
                       avisar=lambda linha: print(linha, file=sys.stderr, flush=True))
    if opcoes.comando == "comparar":
        return {"registros_por_classe": comparar(opcoes.pasta, opcoes.base_release)}
    if opcoes.comando == "preparar-release":
        tratados = _tratados_do_site(opcoes.site, opcoes.coleta, opcoes.sem_cadastro, opcoes.cnpj, opcoes.base_release,
                                     opcoes.retiradas)
        indice = preparar_release(opcoes.site, opcoes.destino, tratados)
    else:
        indice = verificar_release(opcoes.pasta)
    return {"arquivos": len(indice["arquivos"]) + 1, "bytes": sum(arquivo["bytes"] for arquivo in indice["arquivos"]),
            "registros": indice["registros"], "coleta_fim": indice["coleta_fim"]}


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m observatorio.coletar", description=__doc__.splitlines()[0])
    comandos = leitor.add_subparsers(dest="comando", required=True)
    c = comandos.add_parser("coletar", help="coleta ou retoma (usa a rede)")
    c.add_argument("--pasta", type=Path, default=PASTA, help="pasta da coleta (padrão: dados/coleta_fase1)")
    c.add_argument("--classe", type=int, nargs="+", default=[], help="classes do catálogo, com todos os PDMs ativos")
    c.add_argument("--pdm", type=int, nargs="+", default=[], help="PDMs")
    c.add_argument("--codigo", type=int, nargs="+", default=[], help="códigos de item do catálogo")
    c.add_argument("--teto", type=int, help="máximo de requisições nesta execução (padrão: o do catálogo de fontes)")
    c.add_argument("--depois-de-bloqueio", action="store_true", help="volta a coletar depois de a fonte ter bloqueado")
    q = comandos.add_parser("comparar", help="confere se alguma classe encolheu demais desde uma versão anterior (sem rede)")
    q.add_argument("--pasta", type=Path, default=PASTA, help="pasta de uma coleta terminada (padrão: dados/coleta_fase1)")
    q.add_argument("--base-release", type=Path, required=True, help="a pasta com os anexos da versão anterior")
    r = comandos.add_parser("preparar-release", help="separa os anexos de uma versão (sem rede)")
    r.add_argument("--site", type=Path, default=SITE, help="pasta do site gerado (padrão: build/fase1)")
    r.add_argument("--destino", type=Path, default=RELEASE, help="pasta nova para os anexos (padrão: build/release)")
    r.add_argument("--coleta", type=Path, help="a pasta de coleta usada na geração; sem ela, o cache da investigação")
    r.add_argument("--cnpj", type=Path, help="a pasta do cadastro usada na geração, se ela foi feita com --cnpj")
    r.add_argument("--sem-cadastro", action="store_true", help="se a geração foi feita com --sem-cadastro")
    r.add_argument("--base-release", type=Path, help="a pasta da versão anterior usada na geração, se ela foi feita com --base-release")
    r.add_argument("--retiradas", type=Path, help="o arquivo de pedidos de retirada usado na geração, se ela foi feita com --retiradas")
    v = comandos.add_parser("verificar-release", help="confere uma pasta de anexos (sem rede)")
    v.add_argument("pasta", type=Path)
    opcoes = leitor.parse_args(argumentos)
    try:
        resumo = _comando(opcoes)
    except KeyboardInterrupt:
        print("Interrompida. Rode o mesmo comando para retomar de onde parou.", file=sys.stderr)
        return SAIDA_RETOMAVEL
    except (coleta.TetoAtingido, RespostaInesperada, FonteMudou) as erro:
        print(f"{erro}. Rode o mesmo comando para retomar de onde parou.", file=sys.stderr)
        return SAIDA_RETOMAVEL
    except (coleta.ErroDeColeta, PedidoInvalido, precos.ContratoInvalido, CriterioDesconhecido, ColetaIncompleta, ColetaCorrompida,
            QuedaGrande, ReleaseInvalido, AcumuloInvalido, retiradas.RetiradasInvalidas, exportar.ConciliacaoAberta, exportar.DadoPessoalNaSaida,
            fornecedores.CruzamentoIncompleto, MedicaoInterrompida) as erro:
        print(f"{'Fonte bloqueada: ' if isinstance(erro, coleta.FonteBloqueada) else ''}{erro}", file=sys.stderr)
        return SAIDA_ERRO
    print(json.dumps(resumo, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    # O módulo de verdade, e não esta cópia: gerar.py importa observatorio.coletar, e as exceções precisam ser as mesmas.
    from observatorio.coletar import main as principal
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(principal())
