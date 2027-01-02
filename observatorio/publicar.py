"""Entradas e passos do fluxo de publicação, `.github/workflows/publicar.yml`.

O fluxo passa tudo o que foi digitado no disparo por variável de ambiente. Cada passo confere todas elas de
novo antes de fazer qualquer coisa e chama os outros programas do pacote com uma lista de argumentos, sem
terminal no meio. O que não tem a forma esperada para o passo, e a mensagem diz o nome da variável, nunca o
valor: uma linha estranha no log do runner poderia ser lida como comando.

Variáveis: CLASSES, MES_CNPJ, SEM_CADASTRO, SEM_IPCA, INCLUIR_ANP, TETO_REQUISICOES, ACEITAR_QUEDA, PUBLICAR_SITE, PUBLICAR_RELEASE,
TAG_RELEASE, RELEASE_ANTERIOR, CANAL_URL, CANAL_RETIRADA_URL, URL_BASE, RESPONSAVEL,
VERIFICACAO_GOOGLE e GITHUB_REPOSITORY, que o runner já define.

Para publicar o site, os dois canais são obrigatórios. O de retirada não pode ficar no GitHub: lá todo pedido é
público, e quem pede a retirada de um dado seu precisa de um formulário privado. No ensaio, sem CANAL_URL, o
canal de erro é a página de issues do repositório.

URL_BASE é o endereço público do site, para os links do feed de novidades, o mapa do site e a prévia de link. É opcional: sem ela, os links do
feed são relativos, e o resto não sai.

RELEASE_ANTERIOR é a tag de uma versão já publicada. O fluxo baixa os anexos dela para `build/release-anterior`,
o cruzamento confere de novo quem tem nome nela, e a geração mantém as classes que esta rodada não pediu. Vazia, o
site sai só com as classes da rodada.

Com versão anterior, a coleta é comparada com ela antes de ir à Receita: se uma classe encolheu demais (`coletar.comparar`), a rodada
para e o que está no ar continua. Quem conferiu na fonte que a queda é verdadeira repete com ACEITAR_QUEDA.

O runner não tem o arquivo de pedidos de retirada, que fica só na máquina de quem os atende. Uma versão feita com
pedidos não serve de base aqui: a rodada para antes do primeiro pedido a qualquer fonte e se faz na máquina que tem o
arquivo.

A série do IPCA é o primeiro pedido da rodada, e um só. Se o IBGE não responde ou a série não segue o contrato, a rodada para
ali, antes de gastar pedido às outras fontes: o site não perde os valores corrigidos sem alguém decidir. Para publicar assim
mesmo, só com os valores da época, SEM_IPCA.

Os preços de bomba da ANP só entram com INCLUIR_ANP. Eles vêm logo depois do IPCA, pelo mesmo motivo: se a ANP não responde ou
um arquivo não segue o contrato, a rodada para antes das outras fontes, e quem dispara pode repetir sem eles.

Fonte que falha no meio não perde a rodada: o programa que saiu com `coletar.SAIDA_RETOMAVEL` roda de novo depois de uma espera, de
onde parou, até três vezes ao todo. O teto de requisições de cada fonte vale para a soma de tudo o que a rodada pede a ela: cada
execução recebe em --teto só o que as anteriores deixaram, inclusive a dos sócios depois do download do cadastro. Sem sobra, o
passo para. Bloqueio, resposta fora do contrato e entrada recusada param na primeira vez.

Passos, na ordem: validar, ipca (rede), anp (rede), coletar (rede), cadastro (rede), gerar e preparar-release. A coleta bruta
fica em `dados/coleta_workflow`, a série do IPCA em `dados/ipca_workflow.json`, os arquivos da ANP em `dados/anp_workflow` e os
resumos deles em `dados/anp_workflow.json`, o site em `build/site` e os anexos em `build/release`.

Rodar: python -m observatorio.publicar validar
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import sys
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from types import ModuleType

from investigacao.coleta import carregar_catalogo
from observatorio import cnpj, coletar, gerar, ipca, novidades, referencias, retiradas, site

COLETA = coletar.RAIZ / "dados" / "coleta_workflow"
IPCA = coletar.RAIZ / "dados" / "ipca_workflow.json"
ANP = coletar.RAIZ / "dados" / "anp_workflow.json"  # os arquivos baixados ficam na pasta de mesmo nome
SITE = coletar.RAIZ / "build" / "site"
RELEASE = coletar.RELEASE
RELEASE_ANTERIOR = coletar.RAIZ / "build" / "release-anterior"
PAUSAS = (60, 300)  # segundos antes da segunda e da terceira rodada de um programa que a fonte interrompeu

# fullmatch em todas: com ^ e $, um valor terminado em quebra de linha passaria.
_CODIGO = re.compile(r"[0-9]{1,10}")  # dez algarismos é o que cabe no nome de um Parquet
_MES = re.compile(r"[0-9]{4}-(?:0[1-9]|1[0-2])")
_TETO = re.compile(r"[0-9]{1,9}")
_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")  # começando por hífen, o gh leria uma opção
_REPOSITORIO = re.compile(r"[A-Za-z0-9_-]+/[A-Za-z0-9._-]+")
_NO_GITHUB = re.compile(r"https://(?:[^/]*\.)?github\.com\.?(?:/.*)?", re.IGNORECASE)


class ParametroInvalido(ValueError):
    """Uma entrada do fluxo não tem a forma esperada. A mensagem traz o nome da variável, nunca o valor."""


@dataclass(frozen=True)
class Parametros:
    """As entradas já conferidas. `mes_cnpj` é None quando a geração dispensa o cadastro, e `release_anterior`, quando o
    site sai só com as classes da rodada. `aceitar_queda` dispensa a comparação com ela. `com_ipca` diz se os preços são
    corrigidos, e `com_anp`, se os combustíveis aparecem ao
    lado do preço de bomba. `url_base` é None quando os links do feed são relativos."""
    classes: tuple[int, ...]
    mes_cnpj: str | None
    teto: int
    publicar_site: bool
    publicar_release: bool
    tag: str | None
    canal: str
    canal_retirada: str | None
    release_anterior: str | None = None
    aceitar_queda: bool = False
    com_ipca: bool = True
    com_anp: bool = False
    url_base: str | None = None
    responsavel: str | None = None
    verificacao_google: str | None = None


# ---------- conferência ----------

def _trava(ambiente: Mapping[str, str], nome: str) -> bool:
    valor = ambiente.get(nome, "")
    if valor not in ("true", "false"):
        raise ParametroInvalido(f"{nome} precisa ser true ou false")
    return valor == "true"


def _classes(ambiente: Mapping[str, str]) -> tuple[int, ...]:
    partes = [parte for parte in ambiente.get("CLASSES", "").split(" ") if parte]
    if not partes or not all(_CODIGO.fullmatch(parte) and int(parte) for parte in partes):
        raise ParametroInvalido("CLASSES precisa ter um ou mais códigos de classe, só com algarismos, separados por espaço")
    return tuple(int(parte) for parte in partes)


def _mes(ambiente: Mapping[str, str], sem_cadastro: bool) -> str | None:
    valor = ambiente.get("MES_CNPJ", "")
    if valor and not _MES.fullmatch(valor):
        raise ParametroInvalido("MES_CNPJ precisa estar no formato AAAA-MM")
    if not valor and not sem_cadastro:
        raise ParametroInvalido("MES_CNPJ é obrigatório; para gerar sem nome de fornecedor, use SEM_CADASTRO")
    return None if sem_cadastro else valor


def _teto(ambiente: Mapping[str, str]) -> int:
    valor, maximo = ambiente.get("TETO_REQUISICOES", ""), carregar_catalogo()["fontes"][coletar.DOMINIO]["teto"]
    if not _TETO.fullmatch(valor) or not 0 < int(valor) <= maximo:
        raise ParametroInvalido(f"TETO_REQUISICOES precisa ser um inteiro de 1 a {maximo}, o teto do catálogo de fontes")
    return int(valor)


def tag_valida(valor: str) -> bool:
    """Um nome de tag que o Git aceita e que nenhum programa lê como opção."""
    return bool(_TAG.fullmatch(valor)) and ".." not in valor and not valor.endswith((".", ".lock"))


def _tag(ambiente: Mapping[str, str], nome: str) -> str | None:
    valor = ambiente.get(nome, "")
    if not valor:
        return None
    if not tag_valida(valor):
        raise ParametroInvalido(f"{nome} só pode ter letras sem acento, algarismos, ponto, sublinhado e hífen, começa por "
                                "letra ou algarismo e precisa ser um nome de tag que o Git aceite")
    return valor


def _tags(ambiente: Mapping[str, str], publicar_release: bool) -> tuple[str | None, str | None]:
    """A tag da versão nova e a da anterior."""
    nova, anterior = _tag(ambiente, "TAG_RELEASE"), _tag(ambiente, "RELEASE_ANTERIOR")
    if publicar_release and nova is None:
        raise ParametroInvalido("TAG_RELEASE é obrigatória para criar a versão")
    if publicar_release and nova == anterior:
        raise ParametroInvalido("TAG_RELEASE precisa ser diferente de RELEASE_ANTERIOR: a versão nova não substitui a que ela usa")
    return nova, anterior


def _endereco(ambiente: Mapping[str, str], nome: str, obrigatorio: bool) -> str | None:
    valor = ambiente.get(nome, "")
    if not valor:
        if obrigatorio:
            raise ParametroInvalido(f"{nome} é obrigatório para publicar o site: configure a variável do repositório")
        return None
    try:
        return site.canal_valido(valor)
    except ValueError:
        raise ParametroInvalido(f"{nome} precisa ser um endereço https simples") from None


def _url_base(ambiente: Mapping[str, str]) -> str | None:
    try:
        return novidades.url_base_valida(ambiente.get("URL_BASE") or None)
    except novidades.UrlInvalida:
        raise ParametroInvalido("URL_BASE precisa ser o endereço https do site, com o domínio e as pastas") from None


def _responsavel(ambiente: Mapping[str, str]) -> str | None:
    try:
        return site.responsavel_valido(ambiente.get("RESPONSAVEL") or None)
    except ValueError:
        raise ParametroInvalido(f"RESPONSAVEL precisa ser uma linha simples de até {site.MAXIMO_RESPONSAVEL} caracteres, "
                                "sem quebra de linha nem caractere de controle") from None


def _verificacao_google(ambiente: Mapping[str, str]) -> str | None:
    try:
        return site.verificacao_valida(ambiente.get("VERIFICACAO_GOOGLE") or None)
    except ValueError:
        raise ParametroInvalido("VERIFICACAO_GOOGLE precisa ser só o valor de content que o Google Search Console mostra, sem a marcação") from None


def _issues_do_repositorio(ambiente: Mapping[str, str]) -> str:
    repositorio = ambiente.get("GITHUB_REPOSITORY", "")
    if not _REPOSITORIO.fullmatch(repositorio):
        raise ParametroInvalido("GITHUB_REPOSITORY precisa ser dono/repositório quando CANAL_URL não está configurado")
    return f"https://github.com/{repositorio}/issues"


def conferir(ambiente: Mapping[str, str]) -> Parametros:
    """As entradas do fluxo, ou ParametroInvalido na primeira que não serve.

    O formato é conferido mesmo no que a rodada não vai usar: a tag de um ensaio e o mês de uma geração sem
    cadastro também são recusados se estiverem errados.
    """
    publicar_site, publicar_release = _trava(ambiente, "PUBLICAR_SITE"), _trava(ambiente, "PUBLICAR_RELEASE")
    canal = _endereco(ambiente, "CANAL_URL", publicar_site)
    canal_retirada = _endereco(ambiente, "CANAL_RETIRADA_URL", publicar_site)
    if canal_retirada and _NO_GITHUB.fullmatch(canal_retirada):
        raise ParametroInvalido("CANAL_RETIRADA_URL precisa ser um formulário privado, e o que se escreve no GitHub é público")
    tag, release_anterior = _tags(ambiente, publicar_release)
    return Parametros(
        classes=_classes(ambiente), mes_cnpj=_mes(ambiente, _trava(ambiente, "SEM_CADASTRO")), teto=_teto(ambiente),
        publicar_site=publicar_site, publicar_release=publicar_release, tag=tag,
        canal=canal or _issues_do_repositorio(ambiente), canal_retirada=canal_retirada, release_anterior=release_anterior,
        aceitar_queda=_trava(ambiente, "ACEITAR_QUEDA"), com_ipca=not _trava(ambiente, "SEM_IPCA"),
        com_anp=_trava(ambiente, "INCLUIR_ANP"), url_base=_url_base(ambiente),
        responsavel=_responsavel(ambiente), verificacao_google=_verificacao_google(ambiente))


# ---------- passos ----------

COM_REDE = {"baixar", "baixar-anp", "coletar", "atualizar-socios"}  # os comandos que aceitam --teto
PASSOS = ("ipca", "anp", "coletar", "cadastro", "gerar", "preparar-release")
DISPENSADOS = {"ipca": "Geração sem a série do IPCA: só valores da época",
               "anp": "Geração sem os preços de bomba da ANP: nada a baixar", "cadastro": "Geração sem cadastro: nada a buscar na Receita"}


def comandos(parametros: Parametros) -> dict[str, list[tuple[ModuleType, list[str]]]]:
    """Os programas de cada passo, com os argumentos em lista."""
    mes = parametros.mes_cnpj
    das_classes = ["--coleta", str(COLETA), *(["--base-release", str(RELEASE_ANTERIOR)] if parametros.release_anterior else [])]
    da_geracao = [*das_classes, *(["--cnpj", str(cnpj.pasta_do_mes(mes))] if mes else ["--sem-cadastro"])]
    canais = ["--canal", parametros.canal]
    if parametros.canal_retirada:
        canais += ["--canal-retirada", parametros.canal_retirada]
    comparacao = [(coletar, ["comparar", "--pasta", str(COLETA), "--base-release", str(RELEASE_ANTERIOR)])]
    return {
        "ipca": [(ipca, ["baixar", "--saida", str(IPCA)])] if parametros.com_ipca else [],
        "anp": [(referencias, ["baixar-anp", "--pasta", str(ANP.with_suffix("")), "--saida", str(ANP)])] if parametros.com_anp else [],
        "coletar": [(coletar, ["coletar", "--pasta", str(COLETA), "--teto", str(parametros.teto),
                               "--classe", *map(str, parametros.classes)]),
                    *(comparacao if parametros.release_anterior and not parametros.aceitar_queda else [])],
        "cadastro": [(cnpj, ["baixar", "--mes", mes]), (cnpj, ["atualizar-socios", "--mes", mes, *das_classes])] if mes else [],
        "gerar": [(gerar, [*da_geracao, *(["--ipca", str(IPCA)] if parametros.com_ipca else []),
                           *(["--anp", str(ANP)] if parametros.com_anp else []),
                           *(["--url-base", parametros.url_base] if parametros.url_base else []),
                           *(["--responsavel", parametros.responsavel] if parametros.responsavel else []),
                           *(["--verificacao-google", parametros.verificacao_google] if parametros.verificacao_google else []),
                           "--saida", str(SITE), *canais])],
        "preparar-release": [(coletar, ["preparar-release", "--site", str(SITE), "--destino", str(RELEASE), *da_geracao])]}


def _teto_e_sobra(modulo: ModuleType, parametros: Parametros) -> tuple[int, int]:
    """O teto da fonte e o que sobra dele depois de todas as execuções contadas na pasta da rodada. Cada execução conta do zero, e
    nem retomar nem passar ao comando seguinte pode render um teto novo."""
    pastas = {coletar: COLETA, ipca: IPCA.with_suffix(""), referencias: ANP.with_suffix("")}
    pasta = cnpj.pasta_do_mes(parametros.mes_cnpj) if modulo is cnpj else pastas[modulo]
    teto = parametros.teto if modulo is coletar else carregar_catalogo()["fontes"][modulo.DOMINIO]["teto"]
    return teto, teto - sum(conta["requisicoes"] for conta in coletar._contas(pasta, modulo.DOMINIO))


def _com_teto(lista: list[str], teto: int) -> list[str]:
    """Os mesmos argumentos, com o teto trocado ou, se não havia, no fim."""
    if "--teto" not in lista:
        return [*lista, "--teto", str(teto)]
    posicao = lista.index("--teto") + 1
    return [*lista[:posicao], str(teto), *lista[posicao + 1:]]


def _executar(modulo: ModuleType, lista: list[str]) -> int:
    print(f"python -m {modulo.__name__} {shlex.join(lista)}", file=sys.stderr, flush=True)
    return modulo.main(lista)


def _rodar(modulo: ModuleType, lista: list[str], parametros: Parametros) -> int:
    """Roda um programa e, se a fonte o interrompeu, espera e roda de novo de onde ele parou. Devolve o código da última vez. Sem
    sobra no teto da fonte, para antes de abrir o programa."""
    if lista[0] not in COM_REDE:
        return _executar(modulo, lista)
    for pausa in (0, *PAUSAS):
        teto, restam = _teto_e_sobra(modulo, parametros)
        if restam <= 0:
            print(f"{modulo.DOMINIO}: o teto de {teto} requisições já foi gasto pelas execuções desta rodada", file=sys.stderr)
            return coletar.SAIDA_RETOMAVEL
        if restam < teto:
            lista = _com_teto(lista, restam)
        if pausa:
            print(f"O programa roda de novo sozinho, de onde parou, em {pausa} segundos.", file=sys.stderr, flush=True)
            time.sleep(pausa)
        codigo = _executar(modulo, lista)
        if codigo != coletar.SAIDA_RETOMAVEL:
            break
    return codigo


def main(argumentos: list[str] | None = None, ambiente: Mapping[str, str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m observatorio.publicar", description=__doc__.splitlines()[0])
    leitor.add_argument("passo", choices=("validar", *PASSOS), help="validar só confere as entradas; os outros conferem e rodam")
    passo = leitor.parse_args(argumentos).passo
    try:
        parametros = conferir(os.environ if ambiente is None else ambiente)
    except ParametroInvalido as erro:
        print(f"Entrada recusada: {erro}", file=sys.stderr)
        return coletar.SAIDA_ERRO
    if passo == "validar":
        print(json.dumps(asdict(parametros), ensure_ascii=False, indent=1))
        return 0
    if passo in ("ipca", "anp", "coletar", "cadastro") and parametros.release_anterior and coletar.feita_com_retiradas(RELEASE_ANTERIOR):
        print("A versão anterior foi feita com pedidos de retirada, e o arquivo deles não existe aqui. Rode a coleta e a geração na "
              "máquina que o tem, com --retiradas", file=sys.stderr)
        return coletar.SAIDA_ERRO
    try:
        retiradas.conferir(retiradas.NENHUMA)
    except retiradas.RetiradasInvalidas as erro:
        print(str(erro), file=sys.stderr)
        return coletar.SAIDA_ERRO
    da_vez = comandos(parametros)[passo]
    if not da_vez:
        print(DISPENSADOS[passo], file=sys.stderr)
    for modulo, lista in da_vez:
        if codigo := _rodar(modulo, lista, parametros):
            return codigo
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
