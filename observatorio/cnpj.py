"""Cadastro do CNPJ de um mês, cruzado com os fornecedores de qualquer carga.

Cada mês tem uma pasta fora do Git, `dados/cnpj/<AAAA-MM>/`, com os arquivos de Empresas, Simples e
Naturezas, o `manifesto.json` do download e o índice `indice_fornecedores.json`. A pasta de 2026-11 é a
mesma da medição 15, e o que ela já baixou é aproveitado. Leiaute, conferências e regras são os de
`investigacao/`, importados de lá.

São três passos:

- `baixar` (rede): traz os 12 arquivos, conferindo tamanho, etag, CRC e SHA-256, e pula os que já estão;
- `cruzar` (sem rede): lê Empresas e Simples em disco para os CNPJs básicos da carga que o índice não
  tem. As contagens de sócios da investigação valem se forem dos mesmos arquivos;
- `atualizar-socios` (rede): faz o mesmo e lê os 10 arquivos de sócios em fluxo, só se faltar a contagem
  de algum CNPJ. Nada de sócio é gravado além do número e do tipo.

O índice guarda, por CNPJ básico, a natureza, a opção pelo MEI e o número e tipo de sócios. O valor nulo
quer dizer que o CNPJ foi procurado e não está no arquivo; a chave ausente, que ainda não foi procurado.
Ele não tem razão social, nome nem documento de sócio, e a gravação recusa qualquer campo fora do
formato. Vale para uma versão dos arquivos: se Empresas ou Simples mudam de SHA-256, ou se a Receita
publica outros arquivos de sócios, ele é descartado inteiro.

A geração só lê a pasta. Se faltar um CNPJ, ela para com a quantidade que falta e o comando a rodar. A
razão social é lida em disco, fica na memória e só é pedida para quem a regra de mascaramento já exibe, para quem
a versão anterior exibia e para quem pediu a retirada.

Com --base-release, entram também os CNPJs básicos que têm nome nas classes mantidas da versão anterior: é o que
permite conferir de novo se eles ainda podem aparecer. A pasta passa por `coletar.verificar_release` antes de ser lida.

O teto da Receita no catálogo de fontes vale para cada execução, contada em `execucoes/` dentro da pasta
do mês, sem tocar o cache nem a conta da investigação. Os dois passos com rede aceitam um menor em --teto. Uma
execução por vez na pasta. Avisos e mensagens de erro trazem arquivo, linha e contagem, nunca CNPJ, CPF, razão
social ou nome.

Rodar: python -m observatorio.cnpj baixar --mes 2026-11
       python -m observatorio.cnpj cruzar --mes 2026-11 --coleta dados/coleta_fase1
       python -m observatorio.cnpj atualizar-socios --mes 2026-11 --coleta dados/coleta_fase1
       python -m observatorio.gerar --coleta dados/coleta_fase1 --cnpj dados/cnpj/2026-11
Sem --coleta, a carga é a do cache da investigação. Se a geração usa --base-release, os dois cruzamentos também usam.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import urllib.parse
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path

from investigacao import coleta as cliente
from investigacao import m14_arquivos_do_cnpj as m14
from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from investigacao.arquivos_cnpj import (DownloadIncompleto, baixar_arquivo, conferir_espaco, gravar_manifesto, ja_baixado,
                                        sha256_do_arquivo)
from investigacao.cadastro_cnpj import (_CNPJ_BASICO, _NATUREZA, OPCOES, PASTA_DESTINO, SEM_SOCIO, TETO_DE_REPETIDOS,
                                        TIPO_INDETERMINADO, Vistos, ler_empresas, ler_simples)
from investigacao.comum import Medicao
from investigacao.m05_precos import CriterioDesconhecido
from observatorio import acervo, coletar, exportar, fornecedores, precos

DOMINIO = m14.DOMINIO
MANIFESTO = m15.MANIFESTO.name
INDICE = "indice_fornecedores.json"
GRUPOS_DO_INDICE = ("Empresas", "Simples")
CAMPOS_DO_INDICE = frozenset({"mes", "arquivos_sha256", "basicos_repetidos_em_empresas", "natureza", "opcao_mei", "socios"})
TIPOS_NO_INDICE = p.TIPOS_DE_QUADRO | {SEM_SOCIO, TIPO_INDETERMINADO}
_SHA256 = re.compile(r"[0-9a-f]{64}")

Avisar = Callable[[str], None]


class CadastroInvalido(fornecedores.CruzamentoIncompleto):
    """A pasta do mês não tem um cadastro inteiro e coerente."""


def _calado(linha: str) -> None:
    """Quem chama pela biblioteca não recebe avisos, a não ser que peça."""


# ---------- pasta e cliente ----------

def pasta_do_mes(mes: str) -> Path:
    return PASTA_DESTINO / mes


def conferir_pasta(pasta: Path) -> Path:
    """Dentro do repositório, o cadastro só fica numa subpasta de `dados/cnpj/`, que é fora do Git."""
    pasta = Path(pasta).resolve()
    if pasta.is_relative_to(coletar.RAIZ):
        partes = pasta.relative_to(coletar.RAIZ).parts
        if len(partes) < 3 or partes[:2] != ("dados", "cnpj"):
            raise coletar.PedidoInvalido("A pasta do cadastro precisa ser uma subpasta de dados/cnpj/ ou ficar fora do repositório")
    return pasta


def novo_coletor(pasta: Path, transporte=None, transporte_em_fluxo=None, dormir=None,
                 depois_de_bloqueio: bool = False, teto: int | None = None) -> cliente.Coletor:
    """Cliente de uma execução na Receita, com a contagem dentro da pasta do mês."""
    return coletar.cliente_da_execucao(conferir_pasta(pasta), DOMINIO, teto, transporte=transporte, dormir=dormir,
                                       transporte_em_fluxo=transporte_em_fluxo, depois_de_bloqueio=depois_de_bloqueio)


def comando(passo: str, pasta: Path, mes: str, coleta: Path | None = None, base: Path | None = None) -> str:
    """A linha de comando de um passo. Os caminhos saem com barra comum, que vale em qualquer terminal."""
    def caminho(valor: Path) -> str:
        texto = Path(valor).as_posix()
        return f'"{texto}"' if " " in texto else texto

    partes = ["python -m observatorio.cnpj", passo, "--mes", mes]
    if Path(pasta).resolve() != pasta_do_mes(mes).resolve():
        partes += ["--pasta", caminho(pasta)]
    return " ".join(partes + (["--coleta", caminho(coleta)] if coleta else [])
                    + (["--base-release", caminho(base)] if base else []))


# ---------- manifesto do download ----------

def _manifesto_em_disco(pasta: Path) -> dict | None:
    """O manifesto como está, ou None se ainda não há download."""
    caminho = pasta / MANIFESTO
    if not caminho.is_file():
        return None
    manifesto = coletar._ler_objeto(caminho, CadastroInvalido, f"{MANIFESTO} do cadastro (apague-o e rode 'baixar' de novo)")
    if not isinstance(manifesto.get("arquivos"), dict):
        raise CadastroInvalido(f"{MANIFESTO} não tem o formato esperado: apague-o e rode 'baixar' de novo")
    return manifesto


def _do_grupo(listagem: list[dict], grupos) -> list[dict]:
    return [entrada for entrada in listagem if m14.grupo_do_arquivo(entrada["nome"]) in grupos]


def _etags_de_socios(listagem: list[dict]) -> dict[str, str]:
    return {entrada["nome"]: entrada["etag"] for entrada in _do_grupo(listagem, ("Socios",))}


def _registros_do_download(manifesto: dict, grupos=m15.GRUPOS_BAIXADOS) -> list[dict]:
    return [registro for grupo in grupos for registro in m15._arquivos_do_grupo(manifesto, grupo)]


def _ler_manifesto(pasta: Path, mes: str | None = None) -> dict:
    """O manifesto de um download terminado: todos os arquivos em disco e da mesma listagem."""
    manifesto = _manifesto_em_disco(pasta)
    if manifesto is None:
        raise CadastroInvalido("A pasta do cadastro não tem um download: rode 'python -m observatorio.cnpj baixar --mes "
                               f"{mes or 'AAAA-MM'}'")
    if mes is not None and manifesto.get("mes") != mes:
        raise coletar.PedidoInvalido("A pasta do cadastro é de outro mês")
    try:
        certo = m14._MES.fullmatch(manifesto["mes"]) and isinstance(manifesto["pasta_webdav"], str)
        listados = {entrada["nome"]: (entrada["etag"], entrada["bytes"]) for entrada in manifesto["listagem"]}
        registros = _registros_do_download(manifesto)
        certo = certo and all(_SHA256.fullmatch(registro["sha256"]) for registro in registros)
        pendentes = [registro["nome"] for registro in registros
                     if listados.get(registro["nome"]) != (registro["etag"], registro["bytes"])]
        for registro in registros:
            m15._caminho_do_registro(registro, pasta)
    except (KeyError, TypeError, AttributeError):
        certo, pendentes = False, []
    if not certo:
        raise CadastroInvalido(f"{MANIFESTO} não tem o formato esperado: apague-o e rode 'baixar' de novo")
    if pendentes:
        raise CadastroInvalido(f"O download parou no meio, e {len(pendentes)} arquivo(s) são de uma listagem anterior: rode "
                               "'baixar' de novo")
    return manifesto


def _sha256_dos_arquivos(manifesto: dict) -> dict[str, str]:
    return {registro["nome"]: registro["sha256"] for registro in _registros_do_download(manifesto, GRUPOS_DO_INDICE)}


def _conferir_em_disco(manifesto: dict, pasta: Path) -> None:
    """Empresas e Simples ainda são, byte a byte, os que o download conferiu."""
    for nome, sha256 in _sha256_dos_arquivos(manifesto).items():
        if sha256_do_arquivo(pasta / nome) != sha256:
            raise CadastroInvalido(f"{nome}: o SHA-256 em disco difere do calculado no download; rode 'baixar' de novo")


# ---------- baixar ----------

def baixar(mes: str, pasta: Path | None = None, coletor: cliente.Coletor | None = None, avisar: Avisar = _calado) -> dict:
    """Baixa Empresas, Simples e Naturezas do mês e devolve o resumo. O que já está conferido não é baixado de novo.

    O manifesto é regravado a cada arquivo, e o que estava em andamento continua do `.parcial` na execução seguinte.
    """
    if not isinstance(mes, str) or not m14._MES.fullmatch(mes):
        raise coletar.PedidoInvalido("O mês vai no formato AAAA-MM")
    pasta = conferir_pasta(pasta or pasta_do_mes(mes))
    manifesto = _manifesto_em_disco(pasta) or {"mes": mes, "arquivos": {}}
    if manifesto.get("mes") != mes:
        raise coletar.PedidoInvalido("A pasta do cadastro é de outro mês")
    coletor = coletor or novo_coletor(pasta)
    endereco, listagem, listado_em = m15.listar_mes(Medicao(coletor), mes)
    alvo = _do_grupo(listagem, m15.GRUPOS_BAIXADOS)
    pendentes = [entrada for entrada in alvo if not ja_baixado(entrada, manifesto["arquivos"].get(entrada["nome"]), pasta)]
    if pendentes:
        conferir_espaco(pasta, sum(entrada["bytes"] for entrada in pendentes), uso_do_disco=shutil.disk_usage)
    if _etags_de_socios(manifesto.get("listagem") or []) != _etags_de_socios(listagem):
        (pasta / INDICE).unlink(missing_ok=True)  # as contagens guardadas são de outros arquivos de sócios
    manifesto.update(pasta_webdav=endereco, listado_em=listado_em, listagem=listagem)
    gravar_manifesto(pasta / MANIFESTO, manifesto)
    for indice, entrada in enumerate(pendentes, 1):
        avisar(f"[{indice}/{len(pendentes)}] {entrada['nome']}: {entrada['bytes'] / 1024 ** 2:.1f} MiB")
        registro = baixar_arquivo(coletor, endereco + urllib.parse.quote(entrada["nome"]), entrada, pasta)
        manifesto["arquivos"][entrada["nome"]] = {**registro, "listado_em": listado_em}
        gravar_manifesto(pasta / MANIFESTO, manifesto)
    return {"mes": mes, "baixados": len(pendentes), "ja_estavam": len(alvo) - len(pendentes),
            "bytes": sum(entrada["bytes"] for entrada in alvo), "requisicoes_a_receita": m15.requisicoes_a_receita(coletor)}


def mes_mais_novo(coletor: cliente.Coletor, avisar: Avisar = _calado) -> str:
    """O último mês que a Receita publicou inteiro, só pela listagem das pastas, sem baixar nada.

    A pasta do mês novo pode aparecer antes de todos os arquivos chegarem; nesse caso vale o mês anterior. Listagem que falha não é
    mês incompleto: a busca para, em vez de usar um cadastro velho sem ninguém saber.
    """
    medicao, caminho = Medicao(coletor), "/".join(m14.CAMINHO_CNPJ)
    token = m14.token_do_compartilhamento(m14.conferir_no_ar(medicao.obter(m14.RAIZ_RECEITA), "Página inicial").url)
    pastas = [entrada for entrada in m14.listar(medicao, token, caminho) if entrada["pasta"]]
    for _ in range(2):
        mes = m14.mes_mais_recente(pastas)["nome"]
        arquivos = Counter(m14.grupo_do_arquivo(entrada["nome"]) for entrada in m14.listar(medicao, token, f"{caminho}/{mes}")
                           if not entrada["pasta"])
        faltam = sorted(grupo for grupo, esperado in m15.ARQUIVOS_POR_GRUPO.items() if arquivos[grupo] != esperado)
        if not faltam:
            return mes
        avisar(f"O mês {mes} ainda não está inteiro na Receita: {', '.join(faltam)}")
        pastas = [entrada for entrada in pastas if entrada["nome"] != mes]
    raise CadastroInvalido("Nenhum dos dois últimos meses do cadastro está inteiro na Receita")


# ---------- índice do mês ----------

def _quadro_valido(quadro) -> bool:
    quantos, tipo = quadro
    return coletar._natural(quantos) and tipo in TIPOS_NO_INDICE


def _conferir_indice(indice: dict, mes: str) -> None:
    """Só passam os campos e os formatos previstos: um nome no lugar de um código não chega ao disco."""
    try:
        natureza, opcao_mei, socios = indice["natureza"], indice["opcao_mei"], indice["socios"]
        certo = (set(indice) == CAMPOS_DO_INDICE and indice["mes"] == mes
                 and isinstance(indice["arquivos_sha256"], dict)
                 and isinstance(indice["basicos_repetidos_em_empresas"], list)
                 and all(_SHA256.fullmatch(sha256) for sha256 in indice["arquivos_sha256"].values())
                 and natureza.keys() == opcao_mei.keys() and socios.keys() <= natureza.keys()
                 and set(indice["basicos_repetidos_em_empresas"]) <= natureza.keys()
                 and all(_CNPJ_BASICO.fullmatch(basico) for basico in natureza)
                 and all(codigo is None or _NATUREZA.fullmatch(codigo) for codigo in natureza.values())
                 and all(opcao is None or opcao in OPCOES for opcao in opcao_mei.values())
                 and all(quadro is None or _quadro_valido(quadro) for quadro in socios.values()))
    except (KeyError, TypeError, ValueError, AttributeError):
        certo = False
    if not certo:
        raise CadastroInvalido(f"{INDICE} não tem o formato esperado: apague-o e rode 'cruzar' de novo") from None


def _ler_indice(pasta: Path, manifesto: dict) -> dict | None:
    """O índice do mês, ou None se ele ainda não existe ou é de outra versão de Empresas ou do Simples."""
    if not (pasta / INDICE).exists():
        return None
    indice = coletar._ler_objeto(pasta / INDICE, CadastroInvalido, INDICE)
    _conferir_indice(indice, manifesto["mes"])
    return indice if indice["arquivos_sha256"] == _sha256_dos_arquivos(manifesto) else None


def _gravar_indice(pasta: Path, manifesto: dict, indice: dict) -> None:
    _conferir_indice(indice, manifesto["mes"])
    coletar._gravar_inteiro(pasta / INDICE, {**indice, **{campo: dict(sorted(indice[campo].items()))
                                                          for campo in ("natureza", "opcao_mei", "socios")}})


# ---------- o que a investigação já leu ----------

def _da_investigacao(caminho: Path, mes: str) -> dict:
    """Um intermediário local das medições 15 e 16 do mesmo mês; vazio se não há."""
    if not caminho.is_file():
        return {}
    conteudo = coletar._ler_objeto(caminho, CadastroInvalido, f"{caminho.name}, da investigação,")
    return conteudo if conteudo.get("mes") == mes else {}


def _cadastro_da_investigacao(pasta: Path, manifesto: dict, faltam: frozenset[str]) -> dict:
    """Natureza e opção pelo MEI que a medição 16 leu, se foram lidas dos arquivos que estão em disco.

    Ela não anota o SHA-256, só que ele conferiu com o manifesto. Se nenhum arquivo foi baixado depois
    do começo daquela leitura, o SHA-256 é o de hoje. Na dúvida, nada é aproveitado.
    """
    conferencia = _da_investigacao(pasta / m16.CONFERENCIA.name, manifesto["mes"])
    try:
        inicio = datetime.fromisoformat(conferencia["feito_em"]) - timedelta(seconds=conferencia["segundos"])
        conferidos = {arquivo["nome"] for arquivo in conferencia["arquivos"] if arquivo["sha256_confere"] is True}
        serve = conferidos == set(_sha256_dos_arquivos(manifesto)) and all(
            datetime.fromisoformat(registro["baixado_em"]) <= inicio
            for registro in _registros_do_download(manifesto, GRUPOS_DO_INDICE))
        achados = faltam & set(conferencia["interesse"]) if serve else frozenset()
        return {"natureza": {basico: conferencia["natureza"].get(basico) for basico in achados},
                "opcao_mei": {basico: conferencia["opcao_mei"].get(basico) for basico in achados},
                "repetidos": achados & set(conferencia["basicos_repetidos_em_empresas"])}
    except (KeyError, TypeError, ValueError, AttributeError):
        return {"natureza": {}, "opcao_mei": {}, "repetidos": set()}


def _socios_da_investigacao(pasta: Path, manifesto: dict, faltam: frozenset[str]) -> dict:
    """Contagens de sócios das medições 16 e 15, se vieram dos arquivos da listagem de hoje, pelo etag.

    A medição 16 anotou quem procurou, então a ausência também é resposta. A 15 não anotou: dela só vale
    quem foi achado.
    """
    etags, achados = _etags_de_socios(manifesto["listagem"]), {}
    for nome in (m16.SOCIOS.name, m15.SOCIOS_DA_AMOSTRA.name):
        leitura = _da_investigacao(pasta / nome, manifesto["mes"])
        try:
            if {arquivo["nome"]: arquivo["etag"] for arquivo in leitura["arquivos"]} == etags:
                contagem = leitura["contagem"]
                for basico in faltam & set(leitura.get("interesse", contagem)):
                    achados.setdefault(basico, contagem.get(basico))
        except (KeyError, TypeError, AttributeError):
            continue
    return achados


# ---------- cruzar ----------

def _ler_empresas_e_simples(pasta: Path, manifesto: dict, faltam: frozenset[str]) -> dict:
    """Lê os arquivos inteiros em disco, com SHA-256, leiaute e teto de repetidos conferidos."""
    vistos = Vistos(TETO_DE_REPETIDOS, rotulo="em Empresas")
    empresas = m15._ler_grupo(manifesto, "Empresas", ler_empresas, faltam, vistos, pasta)["valores"]
    simples = m15._ler_grupo(manifesto, "Simples", ler_simples, faltam, Vistos(None, rotulo="no Simples"), pasta)["valores"]
    return {"natureza": {basico: empresas.get(basico) for basico in faltam},
            "opcao_mei": {basico: simples.get(basico) for basico in faltam}, "repetidos": faltam & vistos.basicos_repetidos}


def _naturezas_fora_da_tabela(pasta: Path, manifesto: dict) -> list[str]:
    """Códigos que a Receita publica e a regra de mascaramento não conhece. Quem os tem sai sem nome."""
    registro, = _registros_do_download(manifesto, ("Naturezas",))
    tabela = m15.ler_conferido(m15._caminho_do_registro(registro, pasta), registro["sha256"],
                               lambda blocos: m14.ler_naturezas(b"".join(blocos)))
    return sorted({natureza["codigo"] for natureza in tabela} - p.NATUREZAS_CONHECIDAS)


def _cruzar_em_disco(pasta: Path, basicos: frozenset[str], avisar: Avisar) -> tuple[dict, dict, dict]:
    """Completa o índice com tudo o que não precisa de rede e o grava. Devolve o manifesto, o índice e as contagens."""
    manifesto = _ler_manifesto(pasta)
    indice = _ler_indice(pasta, manifesto)
    if indice is None:
        if (pasta / INDICE).exists():
            avisar("O índice era de outra versão dos arquivos da Receita e foi descartado")
        indice = {"mes": manifesto["mes"], "arquivos_sha256": _sha256_dos_arquivos(manifesto),
                  "basicos_repetidos_em_empresas": [], "natureza": {}, "opcao_mei": {}, "socios": {}}
    faltam = basicos.difference(indice["natureza"])
    partes = [_cadastro_da_investigacao(pasta, manifesto, faltam)]
    a_ler = faltam.difference(partes[0]["natureza"])
    if a_ler:
        avisar(f"Lendo Empresas e Simples para {len(a_ler)} CNPJs básicos")
        partes.append(_ler_empresas_e_simples(pasta, manifesto, a_ler))
    else:
        _conferir_em_disco(manifesto, pasta)
    for parte in partes:
        indice["natureza"].update(parte["natureza"])
        indice["opcao_mei"].update(parte["opcao_mei"])
        indice["basicos_repetidos_em_empresas"] = sorted({*indice["basicos_repetidos_em_empresas"], *parte["repetidos"]})
    socios = _socios_da_investigacao(pasta, manifesto, basicos.difference(indice["socios"]))
    indice["socios"].update(socios)
    if faltam or socios:
        _gravar_indice(pasta, manifesto, indice)
    return manifesto, indice, {
        "mes": manifesto["mes"], "cnpjs_basicos": len(basicos), "ja_no_indice": len(basicos) - len(faltam),
        "cadastro_da_investigacao": len(faltam) - len(a_ler), "lidos_dos_arquivos": len(a_ler),
        "socios_da_investigacao": len(socios), "naturezas_fora_da_tabela": _naturezas_fora_da_tabela(pasta, manifesto)}


def _resumo(indice: dict, basicos: frozenset[str], contagens: dict, faltavam: int, requisicoes: int) -> dict:
    def achados(campo: str) -> int:
        return sum(1 for basico in basicos if indice[campo][basico] is not None)

    return {**contagens, "socios_que_faltavam": faltavam, "em_empresas": achados("natureza"), "no_simples": achados("opcao_mei"),
            "com_quadro_de_socios": achados("socios"),
            "repetidos_em_empresas": len(basicos & set(indice["basicos_repetidos_em_empresas"])),
            "requisicoes_a_receita": requisicoes}


def _incompleto(faltam: int, basicos: frozenset[str], pasta: Path, mes: str, coleta: Path | None,
                base: Path | None) -> fornecedores.CruzamentoIncompleto:
    return fornecedores.CruzamentoIncompleto(
        f"{faltam} de {len(basicos)} CNPJs básicos {'da carga e das classes mantidas' if base else 'da carga'} não estão no "
        f"cruzamento de {mes}. Rode: {comando('atualizar-socios', pasta, mes, coleta, base)} (só usa a rede se faltar contagem de "
        "sócios)")


def cruzar(pasta: Path, basicos: frozenset[str], coleta: Path | None = None, avisar: Avisar = _calado,
           base: Path | None = None) -> dict:
    """Cruza os CNPJs básicos sem usar a rede. Se faltar a contagem de sócios de algum, grava o que leu e para.

    `coleta` e `base` são as pastas de onde vieram os CNPJs e só entram no comando que a mensagem de erro sugere.
    """
    pasta = conferir_pasta(pasta)
    manifesto, indice, contagens = _cruzar_em_disco(pasta, basicos, avisar)
    if faltam := basicos.difference(indice["socios"]):
        raise _incompleto(len(faltam), basicos, pasta, manifesto["mes"], coleta, base)
    return _resumo(indice, basicos, contagens, 0, 0)


def atualizar_socios(pasta: Path, basicos: frozenset[str], coletor: cliente.Coletor | None = None, avisar: Avisar = _calado,
                     depois_de_bloqueio: bool = False, teto: int | None = None) -> dict:
    """Cruza os CNPJs básicos e busca na Receita só as contagens de sócios que faltam.

    Os 10 arquivos são lidos em fluxo, e nome e documento de sócio são descartados na leitura de cada linha.
    Com tudo coberto, nenhum cliente é aberto.
    """
    pasta = conferir_pasta(pasta)
    manifesto, indice, contagens = _cruzar_em_disco(pasta, basicos, avisar)
    faltam, requisicoes = basicos.difference(indice["socios"]), 0
    if faltam:
        coletor = coletor or novo_coletor(pasta, depois_de_bloqueio=depois_de_bloqueio, teto=teto)
        avisar(f"Lendo os arquivos de sócios em fluxo para {len(faltam)} CNPJs básicos")
        leitura = m15.ler_socios(manifesto, faltam, coletor)
        indice["socios"].update({basico: leitura["contagem"].get(basico) for basico in faltam})
        _gravar_indice(pasta, manifesto, indice)
        requisicoes = leitura["requisicoes_a_receita"]
    return _resumo(indice, basicos, contagens, len(faltam), requisicoes)


# ---------- leitura na geração ----------

def _basicos(registros: dict[int, dict]) -> frozenset[str]:
    return frozenset(m16.interesse(m16.agrupar_fornecedores(registros)))


def basicos_da_carga(coleta: Path | None = None, base: Path | None = None) -> frozenset[str]:
    """CNPJs básicos dos fornecedores de uma coleta terminada ou, sem ela, do cache da investigação. Não usa a rede.

    Com `base`, mais os que têm nome nas classes que a coleta mantém dessa versão anterior, conferida antes de tudo.
    """
    from observatorio import gerar  # aqui dentro para a biblioteca não depender da geração
    anterior = coletar.carregar_base(base) if base else None
    carga = coletar.carregar_carga(coleta, permitir_vazia=bool(base)) if coleta else gerar.carga_do_cache()
    if anterior:
        acervo.conferir_sobra(anterior, carga.classes, any(carga.lotes))
    basicos = _basicos(precos.juntar(carga.lotes)["registros"])
    return basicos | acervo.basicos_mantidos(anterior, carga.classes) if anterior else basicos


def carregar_cadastro(pasta: Path, registros: dict[int, dict], coleta: Path | None = None,
                      mantidos: frozenset[str] = frozenset(), base: Path | None = None) -> fornecedores.CadastroDoMes:
    """O cadastro dos fornecedores dos registros e dos CNPJs básicos de `mantidos`, só do que já está na pasta.

    Não usa a rede nem grava nada. `coleta` e `base` são como em `cruzar`.
    """
    pasta = conferir_pasta(pasta)
    manifesto, basicos = _ler_manifesto(pasta), _basicos(registros) | mantidos
    indice = _ler_indice(pasta, manifesto)
    if faltam := basicos.difference(indice["socios"] if indice else ()):
        raise _incompleto(len(faltam), basicos, pasta, manifesto["mes"], coleta, base)
    _conferir_em_disco(manifesto, pasta)

    def achados(campo: str) -> dict:
        return {basico: valor for basico in basicos if (valor := indice[campo][basico]) is not None}

    return fornecedores.CadastroDoMes(
        mes=manifesto["mes"], natureza=achados("natureza"), opcao_mei=achados("opcao_mei"), socios=achados("socios"),
        repetidos=basicos & set(indice["basicos_repetidos_em_empresas"]) if basicos else frozenset(),  # sem CNPJ, não há índice
        ler_razoes_sociais=fornecedores._razoes_sociais_em_disco(manifesto, pasta))


# ---------- linha de comando ----------

def _comando(opcoes: argparse.Namespace) -> dict:
    def avisar(linha: str) -> None:
        print(linha, file=sys.stderr, flush=True)

    if opcoes.comando == "baixar":
        pasta = conferir_pasta(opcoes.pasta or pasta_do_mes(opcoes.mes))
        return baixar(opcoes.mes, pasta, novo_coletor(pasta, depois_de_bloqueio=opcoes.depois_de_bloqueio, teto=opcoes.teto), avisar)
    if opcoes.comando == "atualizar-socios":
        coletar.conferir_teto(DOMINIO, opcoes.teto)  # antes da leitura em disco, e mesmo que não falte sócio nenhum
    pasta = conferir_pasta(opcoes.pasta or pasta_do_mes(opcoes.mes))
    _ler_manifesto(pasta, opcoes.mes)  # antes da carga, que demora mais a ler
    basicos = basicos_da_carga(opcoes.coleta, opcoes.base_release)
    if opcoes.comando == "cruzar":
        return cruzar(pasta, basicos, opcoes.coleta, avisar, opcoes.base_release)
    return atualizar_socios(pasta, basicos, avisar=avisar, depois_de_bloqueio=opcoes.depois_de_bloqueio, teto=opcoes.teto)


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m observatorio.cnpj", description=__doc__.splitlines()[0])
    comandos = leitor.add_subparsers(dest="comando", required=True)
    b = comandos.add_parser("baixar", help="baixa Empresas, Simples e Naturezas de um mês (usa a rede)")
    c = comandos.add_parser("cruzar", help="cruza os fornecedores da carga com os arquivos em disco (sem rede)")
    s = comandos.add_parser("atualizar-socios", help="cruza e busca as contagens de sócios que faltam (usa a rede)")
    for passo in (b, c, s):
        passo.add_argument("--mes", required=True, help="mês do cadastro, AAAA-MM")
        passo.add_argument("--pasta", type=Path, help="pasta do mês (padrão: dados/cnpj/<mês>)")
    for passo in (c, s):
        passo.add_argument("--coleta", type=Path, help="pasta de uma coleta terminada; sem ela, o cache da investigação")
        passo.add_argument("--base-release", type=Path,
                           help="pasta com os anexos de uma versão anterior; cruza também quem tem nome nas classes que ela mantém")
    c.add_argument("--sem-rede", action="store_true", help="deixa explícito o que este passo já faz: não usar a rede")
    for passo in (b, s):
        passo.add_argument("--teto", type=int, help="máximo de requisições nesta execução (padrão: o do catálogo de fontes)")
        passo.add_argument("--depois-de-bloqueio", action="store_true", help="volta a pedir depois de a fonte ter bloqueado")
    opcoes = leitor.parse_args(argumentos)
    try:
        resumo = _comando(opcoes)
    except KeyboardInterrupt:
        print("Interrompido. Rode o mesmo comando para continuar.", file=sys.stderr)
        return coletar.SAIDA_RETOMAVEL
    except (cliente.TetoAtingido, cliente.FalhaDeRede, m14.ReceitaForaDoAr, DownloadIncompleto) as erro:
        print(f"{erro}. Rode o mesmo comando para continuar.", file=sys.stderr)
        return coletar.SAIDA_RETOMAVEL
    except (cliente.ErroDeColeta, fornecedores.CruzamentoIncompleto, coletar.PedidoInvalido, coletar.ColetaIncompleta,
            coletar.ColetaCorrompida, coletar.ReleaseInvalido, acervo.AcumuloInvalido, exportar.ConciliacaoAberta,
            exportar.DadoPessoalNaSaida, precos.ContratoInvalido, CriterioDesconhecido) as erro:
        print(f"{'Fonte bloqueada: ' if isinstance(erro, cliente.FonteBloqueada) else ''}{erro}", file=sys.stderr)
        return coletar.SAIDA_ERRO
    print(json.dumps(resumo, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    # O módulo de verdade, e não esta cópia: fornecedores.py importa observatorio.cnpj, e as exceções precisam ser as mesmas.
    from observatorio.cnpj import main as principal
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(principal())
