"""Medição 15: download dos arquivos do CNPJ de 2026-11, conferência do leiaute e cruzamento com os fornecedores da medição 7.

Cinco passos, rodados um de cada vez, na ordem:

    python -m investigacao.m15_cruzamento_do_cnpj baixar     # rede: lista a pasta 2026-11 e baixa Empresas, Simples e Naturezas
    python -m investigacao.m15_cruzamento_do_cnpj conferir   # sem rede: SHA-256, leiaute, CNPJ com letra, natureza e MEI
    python -m investigacao.m15_cruzamento_do_cnpj repetidos  # sem rede: onde está o CNPJ básico repetido em Empresas
    python -m investigacao.m15_cruzamento_do_cnpj socios     # rede: lê os 10 arquivos de sócios em fluxo, sem gravar
    python -m investigacao.m15_cruzamento_do_cnpj resultado  # sem rede: classes de mascaramento e o resultado versionado

A pasta do mês é fixa (MES): se a Receita publicar outro mês no meio do caminho, nada muda. Os
arquivos e os resultados intermediários ficam em `dados/cnpj/2026-11/`, fora do Git. Os
intermediários guardam, para os CNPJs básicos da amostra, só natureza, opção pelo MEI e contagem
de sócios. O resultado versionado é só agregado. Nenhum passo imprime razão social, nome de
sócio, documento ou CNPJ.

Os fornecedores são os CNPJs válidos distintos da amostra da medição 7, lidos só do cache.
"""
from __future__ import annotations

import contextlib
import ctypes
import hashlib
import json
import sys
import time
import urllib.parse
from collections import Counter
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from investigacao import m07_amostra_resultados as m07
from investigacao import privacidade as p
from investigacao.arquivos_cnpj import (FOLGA_EM_DISCO, baixar_arquivo, conferir_espaco, destino_seguro,
                                        gravar_manifesto, ja_baixado, ler_manifesto, ler_sem_gravar)
from investigacao.cadastro_cnpj import (COLUNAS_EMPRESAS, PASTA_DESTINO, TETO_DE_REPETIDOS, TIPO_INDETERMINADO,
                                        ArquivoInvalido, Perfil, SociosVistos, Vistos, cnpj_basico, contar_socios,
                                        juntar_contagens, ler_empresas, ler_simples, linhas_dos_cnpjs)
from investigacao.coleta import Coletor, ErroDeColeta
from investigacao.comum import PASTA_RESULTADOS, Medicao, gravar
from investigacao.documento import cnpj_valido, normalizar_documento
from investigacao.m14_arquivos_do_cnpj import (CAMINHO_CNPJ, CORPO_PROPFIND, DOMINIO, RAIZ_RECEITA, ListagemInvalida,
                                               conferir_no_ar, endereco_webdav, grupo_do_arquivo, ler_listagem,
                                               ler_naturezas, token_do_compartilhamento)

MES = "2026-11"
PASTA_DO_MES = PASTA_DESTINO / MES
MANIFESTO = PASTA_DO_MES / "manifesto.json"
CONFERENCIA = PASTA_DO_MES / "conferencia.json"
SOCIOS_DA_AMOSTRA = PASTA_DO_MES / "socios_da_amostra.json"
REPETIDOS = PASTA_DO_MES / "repetidos.json"
GRUPOS_BAIXADOS = ("Empresas", "Simples", "Naturezas")
# Quantos arquivos cada grupo tem na pasta de 2026-11 (medição 14). Outra quantidade para a medição.
ARQUIVOS_POR_GRUPO = {"Empresas": 10, "Simples": 1, "Naturezas": 1, "Socios": 10}
M14 = PASTA_RESULTADOS / "m14_arquivos_do_cnpj.json"
TAMANHO_DO_BLOCO = 1024 * 1024


class MedicaoInterrompida(ErroDeColeta):
    pass


def _agora() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _gravar_json(caminho: Path, conteudo: dict) -> None:
    gravar_manifesto(caminho, conteudo)  # mesma gravação atômica do manifesto


def _ler_json(caminho: Path, passo: str) -> dict:
    if not caminho.is_file():
        raise MedicaoInterrompida(f"{caminho.name} não existe: rode antes o passo '{passo}'")
    return json.loads(caminho.read_text(encoding="utf-8"))


def requisicoes_a_receita(coletor: Coletor) -> int:
    return coletor.orcamento().get(DOMINIO, {}).get("requisicoes", 0)


def memoria() -> dict:
    """Memória do processo em MiB: o pico desde o início e o uso atual. None quando não dá para medir."""
    pico = atual = None
    if sys.platform == "win32":
        from ctypes import wintypes

        class Contadores(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t)]

        contadores = Contadores()
        contadores.cb = ctypes.sizeof(contadores)
        kernel32, psapi = ctypes.WinDLL("kernel32"), ctypes.WinDLL("psapi")
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Contadores), wintypes.DWORD]
        if psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(contadores), contadores.cb):
            pico, atual = contadores.PeakWorkingSetSize, contadores.WorkingSetSize
    else:
        import resource
        pico = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
    mib = 1024 ** 2
    return {"pico_mib": round(pico / mib, 1) if pico else None, "atual_mib": round(atual / mib, 1) if atual else None}


# ---------- amostra da medição 7, só do cache ----------

def _sem_rede(*args, **kwargs):
    raise MedicaoInterrompida("A amostra da medição 7 precisa estar no cache; esta leitura não usa a rede")


def fornecedores_da_amostra() -> dict:
    """CNPJs válidos distintos da amostra da medição 7, com o que cada registro da compra informa.

    Devolve {"linhas": n, "fornecedores": {cnpj: {"registros": {(natureza, razão social), ...},
    "naturezas": {...}, "linhas": n, "tipos": {...}}}}. A razão social fica só na memória, para a
    regra de mascaramento ler o formato de firma individual; nunca é gravada nem impressa.
    """
    linhas = m07.coletar(Medicao(Coletor(transporte=_sem_rede, transporte_em_fluxo=_sem_rede)))[0]
    fornecedores: dict[str, dict] = {}
    for linha in linhas:
        cnpj = normalizar_documento(linha.get("niFornecedor"))
        if not cnpj_valido(cnpj):
            continue
        dados = fornecedores.setdefault(cnpj, {"registros": set(), "naturezas": set(), "linhas": 0, "tipos": set()})
        natureza = p.normalizar_natureza(linha.get("naturezaJuridicaId"))
        dados["linhas"] += 1
        dados["naturezas"].add(natureza)
        dados["registros"].add((natureza, str(linha.get("nomeRazaoSocialFornecedor") or "")))
        dados["tipos"].add(linha.get("tipoPessoa") or "não informado")
    return {"linhas": len(linhas), "fornecedores": fornecedores}


def interesse_da_amostra(amostra: dict) -> set[str]:
    return {cnpj_basico(cnpj) for cnpj in amostra["fornecedores"]}


# ---------- passo 1: baixar ----------

def listar_mes(m: Medicao, mes: str = MES) -> tuple[str, list[dict], str]:
    """Lista a pasta do mês, sem cache: o download confere tamanho e etag contra esta listagem. A
    medição usa o mês fixo; `observatorio/cnpj.py` passa o dele."""
    inicial = conferir_no_ar(m.obter(RAIZ_RECEITA), "Página inicial")
    token = token_do_compartilhamento(inicial.url)
    endereco = endereco_webdav(token, "/".join(CAMINHO_CNPJ + (mes,)))
    resposta = m.obter(endereco, usar_cache=False, metodo="PROPFIND",
                       cabecalhos={"Depth": "1", "Content-Type": "application/xml"}, corpo=CORPO_PROPFIND)
    conferir_no_ar(resposta, f"PROPFIND na pasta {mes}")
    if resposta.status != 207:
        raise ListagemInvalida(f"PROPFIND na pasta {mes} devolveu {resposta.status}")
    arquivos = [e for e in ler_listagem(resposta.corpo, endereco) if not e["pasta"]]
    contagem = Counter(grupo_do_arquivo(e["nome"]) for e in arquivos)
    for grupo, esperado in ARQUIVOS_POR_GRUPO.items():
        if contagem[grupo] != esperado:
            raise ListagemInvalida(f"A pasta {mes} tem {contagem[grupo]} arquivos de {grupo}, não {esperado}")
    sem_dados = [e["nome"] for e in arquivos if grupo_do_arquivo(e["nome"]) in ARQUIVOS_POR_GRUPO
                 and not (e["bytes"] and e["etag"])]
    if sem_dados:
        raise ListagemInvalida(f"Listagem sem tamanho ou etag: {sem_dados}")
    return endereco, arquivos, resposta.coletado_em


def baixar() -> None:
    """Lista a pasta do mês e baixa o que falta. A execução e as requisições ficam no manifesto
    mesmo quando o passo para no meio, para a conta de requisições não perder nenhuma."""
    m = Medicao()
    antes = requisicoes_a_receita(m.coletor)
    manifesto = ler_manifesto(MANIFESTO) or {"mes": MES, "arquivos": {}, "execucoes": []}
    if manifesto.get("mes") != MES:
        raise MedicaoInterrompida(f"O manifesto em {MANIFESTO} é de outro mês")
    execucao = {"quando": _agora(), "baixados": [], "ja_estavam": None, "espaco_livre_gib": None,
                "folga_exigida_gib": FOLGA_EM_DISCO / 1024 ** 3, "parou_em": None}
    try:
        endereco, listagem, listado_em = listar_mes(m)
        alvo = [e for e in listagem if grupo_do_arquivo(e["nome"]) in GRUPOS_BAIXADOS]
        pendentes = [e for e in alvo if not ja_baixado(e, manifesto["arquivos"].get(e["nome"]), PASTA_DO_MES)]
        execucao["ja_estavam"] = len(alvo) - len(pendentes)
        if pendentes:
            livre = conferir_espaco(PASTA_DO_MES, sum(e["bytes"] for e in pendentes))
            execucao["espaco_livre_gib"] = round(livre / 1024 ** 3, 1)
        manifesto.update({"pasta_webdav": endereco, "listado_em": listado_em, "listagem": listagem})
        gravar_manifesto(MANIFESTO, manifesto)
        for indice, entrada in enumerate(pendentes, 1):
            print(f"[{indice}/{len(pendentes)}] {entrada['nome']}: {entrada['bytes'] / 1024 ** 2:.1f} MiB", file=sys.stderr)
            registro = baixar_arquivo(m.coletor, endereco + urllib.parse.quote(entrada["nome"]), entrada, PASTA_DO_MES)
            manifesto["arquivos"][entrada["nome"]] = {**registro, "listado_em": listado_em}
            execucao["baixados"].append(entrada["nome"])
            gravar_manifesto(MANIFESTO, manifesto)
            print(f"    {registro['segundos']} s, {registro['tentativas']} tentativa(s), "
                  f"{registro['bytes_descompactados'] / 1024 ** 2:.1f} MiB descompactados", file=sys.stderr)
    except BaseException as erro:
        execucao["parou_em"] = type(erro).__name__
        raise
    finally:
        execucao["requisicoes_a_receita"] = requisicoes_a_receita(m.coletor) - antes
        manifesto["execucoes"].append(execucao)
        gravar_manifesto(MANIFESTO, manifesto)
        print(f"Baixados {len(execucao['baixados'])}, já estavam {execucao['ja_estavam']}; "
              f"{execucao['requisicoes_a_receita']} requisições à Receita nesta execução"
              + (f"; parou em {execucao['parou_em']}." if execucao["parou_em"] else "."), file=sys.stderr)


# ---------- passo 2: conferir (sem rede) ----------

def _blocos_do_arquivo(caminho: Path, soma=None, tamanho_do_bloco: int = TAMANHO_DO_BLOCO) -> Iterator[bytes]:
    with caminho.open("rb") as arquivo:
        while bloco := arquivo.read(tamanho_do_bloco):
            if soma is not None:
                soma.update(bloco)
            yield bloco


def ler_conferido(caminho: Path, sha256: str, leitor, tamanho_do_bloco: int = TAMANHO_DO_BLOCO):
    """Passa o arquivo em disco ao leitor e confere o SHA-256 do arquivo inteiro contra o do manifesto.

    O leitor de zip para no começo do diretório central; o resto do arquivo é lido aqui antes da
    conferência, e o arquivo é fechado mesmo quando o leitor para com erro.
    """
    soma = hashlib.sha256()
    with contextlib.closing(_blocos_do_arquivo(caminho, soma, tamanho_do_bloco)) as blocos:
        resultado = leitor(blocos)
        for _ in blocos:
            pass
    if soma.hexdigest() != sha256:
        raise MedicaoInterrompida(f"{caminho.name}: o SHA-256 em disco difere do calculado no download")
    return resultado


def _juntar_valores(total: dict, parte: dict, grupo: str, tolerados=frozenset()) -> None:
    """Junta o resultado de mais um arquivo do grupo. O mesmo CNPJ com outro valor em outro arquivo
    para, a não ser que esteja em `tolerados` (repetidos de Empresas, mascarados como sem confirmação)."""
    for cnpj, valor in parte.items():
        if total.get(cnpj, valor) != valor:
            if cnpj in tolerados:
                continue
            raise MedicaoInterrompida(f"Um CNPJ básico da amostra aparece em dois arquivos de {grupo} com valores diferentes")
        total[cnpj] = valor


def _arquivos_do_grupo(manifesto: dict, grupo: str) -> list[dict]:
    arquivos = sorted((r for r in manifesto["arquivos"].values() if grupo_do_arquivo(r["nome"]) == grupo),
                      key=lambda r: r["nome"])
    if len(arquivos) != ARQUIVOS_POR_GRUPO[grupo]:
        raise MedicaoInterrompida(f"Manifesto com {len(arquivos)} arquivos de {grupo}: rode o passo 'baixar'")
    return arquivos


def _caminho_do_registro(registro: dict, pasta: Path | None = None) -> Path:
    """O arquivo do manifesto em disco, com o tamanho conferido. Sem `pasta`, a do mês da medição."""
    caminho = destino_seguro(pasta or PASTA_DO_MES, registro["nome"])
    if not caminho.is_file() or caminho.stat().st_size != registro["bytes"]:
        raise MedicaoInterrompida(f"{registro['nome']} ausente ou com outro tamanho: rode o passo 'baixar'")
    return caminho


def _ler_grupo(manifesto: dict, grupo: str, leitor, interesse: set[str], vistos: Vistos, pasta: Path | None = None) -> dict:
    """Lê os arquivos de um grupo em disco. Em Empresas, os CNPJs repetidos ficam em `vistos`, e o
    valor deles na amostra não para a leitura: eles são mascarados como sem confirmação."""
    perfil, valores, arquivos = Perfil(), {}, []
    tolerados = vistos.basicos_repetidos if leitor is ler_empresas else frozenset()
    for registro in _arquivos_do_grupo(manifesto, grupo):
        caminho = _caminho_do_registro(registro, pasta)
        parcial, inicio = Perfil(), time.perf_counter()
        parte = ler_conferido(caminho, registro["sha256"], lambda blocos: leitor(
            blocos, interesse, nome=registro["nome"], perfil=parcial, vistos=vistos))
        _juntar_valores(valores, parte, grupo, tolerados)
        perfil.somar(parcial)
        arquivos.append({"nome": registro["nome"], "linhas": parcial.linhas, "bytes_descompactados": parcial.bytes,
                         "segundos": round(time.perf_counter() - inicio, 1), "sha256_confere": True})
        print(f"{registro['nome']}: {parcial.linhas} linhas, {arquivos[-1]['segundos']} s", file=sys.stderr)
    return {"arquivos": arquivos, "perfil": perfil.resumo(), "cnpjs_basicos_repetidos": vistos.repetidos,
            "valores": valores}


def conferir() -> None:
    manifesto = _ler_json(MANIFESTO, "baixar")
    inicio = time.perf_counter()
    amostra = fornecedores_da_amostra()
    interesse = interesse_da_amostra(amostra)
    repetidos_em_empresas = Vistos(TETO_DE_REPETIDOS, rotulo="em Empresas")
    empresas = _ler_grupo(manifesto, "Empresas", ler_empresas, interesse, repetidos_em_empresas)
    # No Simples, repetição com outra opção pelo MEI para a leitura; sem teto, só contada.
    simples = _ler_grupo(manifesto, "Simples", ler_simples, interesse, Vistos(None, rotulo="no Simples"))

    naturezas_reg, = _arquivos_do_grupo(manifesto, "Naturezas")
    corpo = _caminho_do_registro(naturezas_reg).read_bytes()
    if hashlib.sha256(corpo).hexdigest() != naturezas_reg["sha256"]:
        raise MedicaoInterrompida("Naturezas.zip: o SHA-256 em disco difere do calculado no download")
    naturezas = ler_naturezas(corpo)
    codigos = {n["codigo"] for n in naturezas}

    _gravar_json(CONFERENCIA, {
        "mes": MES, "feito_em": _agora(), "segundos": round(time.perf_counter() - inicio, 1), "memoria": memoria(),
        "Empresas": {k: v for k, v in empresas.items() if k != "valores"},
        "Simples": {k: v for k, v in simples.items() if k != "valores"},
        "Naturezas": {"codigos": len(codigos), "fora_da_tabela_do_codigo": sorted(codigos - p.NATUREZAS_CONHECIDAS),
                      "da_tabela_do_codigo_ausentes": sorted(p.NATUREZAS_CONHECIDAS - codigos),
                      "tabela": naturezas},
        "amostra": {"linhas": amostra["linhas"], "fornecedores": len(amostra["fornecedores"]),
                    "interesse": sorted(interesse), "natureza": empresas["valores"], "opcao_mei": simples["valores"]},
        # Fica só neste arquivo local: o passo 'repetidos' acha as linhas deles, e o 'resultado' os mascara.
        "teto_de_repetidos": TETO_DE_REPETIDOS,
        "basicos_repetidos_em_empresas": sorted(repetidos_em_empresas.basicos_repetidos),
    })
    for grupo, dados in (("Empresas", empresas), ("Simples", simples)):
        resumo = dados["perfil"]
        print(f"{grupo}: {resumo['linhas']} linhas; CNPJ básico com letra em {resumo['linhas_com_letra_no_cnpj_basico']} "
              f"linhas ({resumo['cnpjs_basicos_distintos_com_letra']} distintos); {dados['cnpjs_basicos_repetidos']} "
              f"repetidos; UTF-8 válido: {resumo['valido_em_utf8']}; bytes C1: {resumo['bytes_de_controle_c1']}",
              file=sys.stderr)
    print(f"Amostra: {len(interesse)} CNPJs básicos; {len(empresas['valores'])} em Empresas, "
          f"{len(simples['valores'])} no Simples.", file=sys.stderr)


# ---------- passo 2b: CNPJ básico repetido em Empresas (sem rede) ----------

NOMES_DAS_COLUNAS_DE_EMPRESAS = ("cnpj_basico", "razao_social", "natureza_juridica", "qualificacao_do_responsavel",
                                 "capital_social", "porte", "ente_federativo")


def repetidos() -> None:
    """Onde estão as linhas dos CNPJs básicos que o passo 'conferir' achou repetidos em Empresas.

    Só relê os arquivos quando há repetido, conferindo o SHA-256 de cada um. Grava só o arquivo e
    o número de cada linha e o nome das colunas que mudam entre elas. O CNPJ e o conteúdo das
    colunas não são gravados nem impressos.
    """
    manifesto = _ler_json(MANIFESTO, "baixar")
    conferencia = _ler_json(CONFERENCIA, "conferir")
    inicio = time.perf_counter()
    basicos = frozenset(conferencia["basicos_repetidos_em_empresas"])
    achados = []
    if basicos:
        for registro in _arquivos_do_grupo(manifesto, "Empresas"):
            linhas_do_arquivo = ler_conferido(_caminho_do_registro(registro), registro["sha256"], lambda blocos: (
                linhas_dos_cnpjs(blocos, basicos, registro["nome"], COLUNAS_EMPRESAS)))
            achados += [{**achado, "arquivo": registro["nome"]} for achado in linhas_do_arquivo]
    interesse = set(conferencia["amostra"]["interesse"])
    detalhe = []
    for cnpj in sorted(basicos):
        linhas = [a for a in achados if a["cnpj"] == cnpj]
        if len(linhas) < 2:
            raise MedicaoInterrompida(f"Um CNPJ básico que o passo 'conferir' achou repetido aparece {len(linhas)} "
                                      "vez(es) agora: os arquivos mudaram? Rode 'conferir' de novo")
        diferentes = [nome for indice, nome in enumerate(NOMES_DAS_COLUNAS_DE_EMPRESAS)
                      if len({a["impressoes"][indice] for a in linhas}) > 1]
        detalhe.append({"ocorrencias": [{"arquivo": a["arquivo"], "linha": a["linha"]} for a in linhas],
                        "colunas_diferentes": diferentes,
                        "na_amostra_da_medicao_7": cnpj in interesse})
    # Contadas aqui, nas linhas achadas, e conferidas contra a contagem do passo 'conferir'.
    repeticoes = sum(len(d["ocorrencias"]) - 1 for d in detalhe)
    if repeticoes != conferencia["Empresas"]["cnpjs_basicos_repetidos"]:
        raise MedicaoInterrompida(f"O passo 'repetidos' achou {repeticoes} repetições e o 'conferir' contou "
                                  f"{conferencia['Empresas']['cnpjs_basicos_repetidos']}: rode 'conferir' de novo")
    _gravar_json(REPETIDOS, {"mes": MES, "feito_em": _agora(), "segundos": round(time.perf_counter() - inicio, 1),
                             "repetidos": repeticoes, "cnpjs_basicos": len(detalhe), "detalhe": detalhe})
    print(f"Empresas: {repeticoes} repetição(ões) em {len(detalhe)} CNPJ(s) básico(s): "
          f"{json.dumps([forma_da_repeticao(d) for d in detalhe], ensure_ascii=False)}", file=sys.stderr)


# ---------- passo 3: sócios, em fluxo ----------

def socios() -> None:
    manifesto = _ler_json(MANIFESTO, "baixar")
    conferencia = _ler_json(CONFERENCIA, "conferir")
    leitura = ler_socios(manifesto, frozenset(conferencia["amostra"]["interesse"]))
    _gravar_json(SOCIOS_DA_AMOSTRA, {"mes": MES, "feito_em": _agora(), **leitura})


def ler_socios(manifesto: dict, interesse: frozenset[str], coletor: Coletor | None = None) -> dict:
    """Lê em fluxo os 10 arquivos de sócios da listagem do manifesto, sem gravar, e conta os sócios
    dos CNPJs básicos de interesse. Devolve só contagens, tempos, memória e requisições; quem chama
    grava num arquivo local, fora do Git. Também serve à medição 16 e, com o próprio `coletor`, a
    `observatorio/cnpj.py`."""
    if "listagem" not in manifesto or "pasta_webdav" not in manifesto:
        raise MedicaoInterrompida("O manifesto não tem a listagem da pasta: rode o passo 'baixar' até o fim")
    entradas = sorted((e for e in manifesto["listagem"] if grupo_do_arquivo(e["nome"]) == "Socios"),
                      key=lambda e: e["nome"])
    if len(entradas) != ARQUIVOS_POR_GRUPO["Socios"]:
        raise MedicaoInterrompida(f"A listagem do manifesto tem {len(entradas)} arquivos de sócios")
    coletor = coletor or Coletor()
    antes = requisicoes_a_receita(coletor)
    memoria_antes = memoria()
    total, perfil, arquivos, vistos = {}, Perfil(), [], SociosVistos()
    inicio = time.perf_counter()
    for entrada in entradas:
        def leitor(blocos):
            # Um perfil e uma cópia dos vistos por tentativa: a que recomeça do zero não conta em dobro nem deixa sócio de fora.
            parcial, da_tentativa = Perfil(), vistos.copia()
            return contar_socios(blocos, interesse, perfil=parcial, vistos=da_tentativa), parcial, da_tentativa

        (contagem, parcial, vistos), registro = ler_sem_gravar(
            coletor, manifesto["pasta_webdav"] + urllib.parse.quote(entrada["nome"]), entrada, leitor)
        juntar_contagens(total, contagem)
        perfil.somar(parcial)
        arquivos.append({**registro, "linhas": parcial.linhas, "bytes_descompactados": parcial.bytes})
        print(f"{entrada['nome']}: {parcial.linhas} linhas, {registro['segundos']} s, "
              f"{registro['tentativas']} tentativa(s), memória {memoria()}", file=sys.stderr)
    segundos = round(time.perf_counter() - inicio, 1)
    depois = requisicoes_a_receita(coletor)
    resumo = perfil.resumo()
    print(f"Sócios: {resumo['linhas']} linhas em {segundos} s; CNPJ básico com letra em "
          f"{resumo['linhas_com_letra_no_cnpj_basico']} linhas ({resumo['cnpjs_basicos_distintos_com_letra']} distintos); "
          f"{len(total)} CNPJs de interesse no quadro; {depois - antes} requisições à Receita.", file=sys.stderr)
    return {"segundos": segundos, "memoria_antes": memoria_antes, "memoria_depois": memoria(),
            "requisicoes_a_receita": depois - antes, "arquivos": arquivos, "perfil": resumo,
            "contagem": {cnpj: list(valor) for cnpj, valor in sorted(total.items())}}


# ---------- passo 4: resultado (sem rede) ----------

def motivo(cadastro: p.Cadastro) -> tuple[str, str]:
    """(classe, motivo), na ordem de `privacidade.classe_pelo_cadastro`. A classe é conferida contra a regra."""
    natureza = p.normalizar_natureza(cadastro.natureza)
    if cadastro.repetido is not False:
        return p.SEM_CONFIRMACAO, "CNPJ básico repetido em Empresas"
    if cadastro.mei:
        if natureza is None:
            return p.MEI, "opção pelo MEI, fora de Empresas"
        return p.MEI, "opção pelo MEI" + (" e natureza 2135" if natureza == p.NATUREZA_EMPRESARIO_INDIVIDUAL
                                         else f", natureza {natureza}")
    if natureza == p.NATUREZA_EMPRESARIO_INDIVIDUAL:
        return p.MEI, "natureza 2135 sem opção pelo MEI"
    if natureza is None:
        return p.SEM_CONFIRMACAO, "fora da base do CNPJ"
    if natureza not in p.NATUREZAS_CONHECIDAS:
        return p.SEM_CONFIRMACAO, "natureza fora da tabela"
    if natureza in p.NATUREZAS_NAO_INFORMADAS:
        return p.SEM_CONFIRMACAO, "natureza não informada (0000 ou 8885)"
    if natureza in p.NATUREZAS_DE_UMA_PESSOA:
        return p.UMA_PESSOA, f"natureza de uma pessoa só ({natureza})"
    if natureza in p.LIMITADAS:
        if cadastro.socios is None:
            return p.SEM_CONFIRMACAO, "limitada sem quadro de sócios"
        quantidade, tipo = cadastro.socios
        if tipo == TIPO_INDETERMINADO:
            return p.SEM_CONFIRMACAO, "limitada com qualificação fora da tabela"
        if quantidade == 0:
            return p.SEM_CONFIRMACAO, "limitada sem nenhum sócio no quadro"
        if quantidade == 1:
            if tipo == p.SOCIO_PESSOA_JURIDICA:
                return p.PESSOA_JURIDICA, "limitada com um sócio só, pessoa jurídica"
            return p.UMA_PESSOA, f"limitada com um sócio só, tipo {tipo}"
        return p.PESSOA_JURIDICA, "limitada com mais de um sócio"
    return p.PESSOA_JURIDICA, "demais naturezas"


REPETIDO_EM_EMPRESAS = "repetido em Empresas"


def _ordenado(contagem: Counter) -> dict:
    return dict(sorted(contagem.items(), key=lambda par: (-par[1], str(par[0]))))


def _classe_final(cnpj: str, cadastro: p.Cadastro, registros) -> tuple[str, str, str, str]:
    """Classe e motivo do fornecedor pela regra inteira, mais a classe e o motivo só pelo cadastro.

    Cada registro da compra é classificado por `privacidade.classificar_fornecedor`, com a natureza
    informada e a razão social; o fornecedor fica mascarado se qualquer registro dele ficar. Os
    motivos são conferidos contra essa classificação.
    """
    so_cadastro, porque_cadastro = motivo(cadastro)
    if so_cadastro != p.classificar_fornecedor(cnpj, cadastro=cadastro):
        raise MedicaoInterrompida("A tabela de motivos discorda de privacidade.classificar_fornecedor")
    classes = {p.classificar_fornecedor(cnpj, nome, natureza_juridica=informada, cadastro=cadastro)
               for informada, nome in registros}
    naturezas = sorted({n for n, _ in registros if p.sinal_de_uma_pessoa(natureza_juridica=n)})
    pela_razao_social = any(p.sinal_de_uma_pessoa(nome=nome) for _, nome in registros)
    if so_cadastro != p.PESSOA_JURIDICA:
        if classes != {so_cadastro}:
            raise MedicaoInterrompida("Com o cadastro mascarando, todo registro deveria ter a classe do cadastro")
        return so_cadastro, porque_cadastro, so_cadastro, porque_cadastro
    mascaradas = classes - {p.PESSOA_JURIDICA}
    if bool(mascaradas) != bool(naturezas or pela_razao_social):
        raise MedicaoInterrompida("Os sinais da compra discordam de privacidade.classificar_fornecedor")
    if not mascaradas:
        return p.PESSOA_JURIDICA, porque_cadastro, so_cadastro, porque_cadastro
    sinais = ([f"natureza {'/'.join(naturezas)} informada na compra"] if naturezas else []) + (
        ["razão social no formato de firma individual"] if pela_razao_social else [])
    classe = next(c for c in p.MASCARADOS if c in mascaradas)
    return classe, "o cadastro exibiria; " + " e ".join(sinais), so_cadastro, porque_cadastro


def classificar_amostra(amostra: dict, natureza: dict, opcao_mei: dict, socios_por_cnpj: dict,
                        repetidos=frozenset()) -> dict:
    """Classes e motivos dos fornecedores distintos da amostra, só em contagens.

    A regra é a de 28/11/2026: o cadastro de 2026-11, com os CNPJs básicos repetidos em Empresas
    mascarados como sem confirmação, e qualquer sinal de uma pessoa só no registro da compra.
    `pelo_cadastro_so` mostra o que o cadastro sozinho decidiria.
    """
    classes, motivos, linhas_por_classe = Counter(), Counter(), Counter()
    so_cadastro, sinais = Counter(), Counter()
    por_natureza: dict[str, Counter] = {}
    concordancia, fonte_para_cadastro, trocas = Counter(), Counter(), Counter()
    opcoes, tamanho_do_quadro = Counter(), Counter()
    for cnpj, dados in amostra["fornecedores"].items():
        basico = cnpj_basico(cnpj)
        socios = socios_por_cnpj.get(basico)
        cadastro = p.Cadastro(natureza=natureza.get(basico), mei=opcao_mei.get(basico) == "S",
                              socios=tuple(socios) if socios is not None else None, repetido=basico in repetidos)
        classe, porque, classe_cadastro, _ = _classe_final(cnpj, cadastro, dados["registros"])
        so_cadastro[classe_cadastro] += 1
        if classe_cadastro == p.PESSOA_JURIDICA and classe != p.PESSOA_JURIDICA:
            sinais[porque.removeprefix("o cadastro exibiria; ")] += 1
        classes[classe] += 1
        motivos[(classe, porque)] += 1
        linhas_por_classe[classe] += dados["linhas"]
        opcoes[opcao_mei.get(basico, "fora do Simples")] += 1
        informadas = {n for n in dados["naturezas"] if n is not None}
        pela_fonte = p.classificar_fornecedor(cnpj, natureza_juridica=next(iter(informadas))) if len(informadas) == 1 \
            else "natureza informada ausente ou múltipla"
        fonte_para_cadastro[f"{pela_fonte} -> {classe_cadastro}"] += 1
        if basico in repetidos:
            # A natureza guardada é a da primeira linha, que não vale mais que a outra: fica fora dos
            # agregados por natureza, por quadro de sócios e da comparação com a compra.
            por_natureza.setdefault(REPETIDO_EM_EMPRESAS, Counter())[classe] += 1
            concordancia[REPETIDO_EM_EMPRESAS] += 1
            continue
        chave = natureza.get(basico) or "fora da base"
        por_natureza.setdefault(chave, Counter())[classe] += 1
        if chave in p.LIMITADAS:
            tamanho_do_quadro["sem quadro" if socios is None else
                              f"{min(socios[0], 3)}{'+' if socios[0] >= 3 else ''} sócio(s), tipo {socios[1]}"] += 1

        # Natureza informada pela fonte (medição 7) contra a do cadastro.
        if natureza.get(basico) is None:
            concordancia["fora da base"] += 1
        elif not informadas:
            concordancia["fonte sem natureza"] += 1
        elif informadas == {natureza[basico]}:
            concordancia["igual"] += 1
        else:
            concordancia["diferente"] += 1
            trocas[f"{'/'.join(sorted(informadas))} -> {natureza[basico]}"] += 1

    total = sum(classes.values())
    return {
        "regra": "cadastro de 2026-11 (decisão de 27/11/2026), CNPJ básico repetido em Empresas sem confirmação "
                 "e qualquer sinal de uma pessoa só no registro da compra (decisões de 28/11/2026); o fornecedor "
                 "fica mascarado se qualquer registro dele ficar",
        "fornecedores_distintos": total,
        "visiveis": classes[p.PESSOA_JURIDICA],
        "mascarados": total - classes[p.PESSOA_JURIDICA],
        "pelo_cadastro_so": {"visiveis": so_cadastro[p.PESSOA_JURIDICA], "por_classe": _ordenado(so_cadastro)},
        "mascarados_por_sinal_da_compra": _ordenado(sinais),
        "repetidos_em_empresas_na_amostra": sum(1 for cnpj in amostra["fornecedores"] if cnpj_basico(cnpj) in repetidos),
        "por_classe": _ordenado(classes),
        "por_motivo": [{"classe": classe, "motivo": porque, "fornecedores": n}
                       for (classe, porque), n in sorted(motivos.items(), key=lambda par: (-par[1], par[0]))],
        "fora_da_base": motivos[(p.SEM_CONFIRMACAO, "fora da base do CNPJ")],
        "natureza_fora_da_tabela": motivos[(p.SEM_CONFIRMACAO, "natureza fora da tabela")],
        "linhas_da_amostra_por_classe": _ordenado(linhas_por_classe),
        "por_natureza": {codigo: dict(sorted(contagem.items())) for codigo, contagem in
                         sorted(por_natureza.items(), key=lambda par: (-sum(par[1].values()), par[0]))},
        "opcao_pelo_mei": _ordenado(opcoes),
        "limitadas_por_quadro_de_socios": _ordenado(tamanho_do_quadro),
        "natureza_da_fonte_contra_a_do_cadastro": _ordenado(concordancia),
        "naturezas_que_mudaram": _ordenado(trocas),
        "classe_pela_natureza_da_fonte_contra_classe_so_pelo_cadastro": _ordenado(fonte_para_cadastro),
    }


def forma_da_repeticao(detalhe: dict) -> dict:
    """O que vai para o resultado sobre um CNPJ básico repetido. Arquivo e número de linha
    apontariam para um registro e ficam só no intermediário local."""
    ocorrencias = detalhe["ocorrencias"]
    arquivos = {o["arquivo"] for o in ocorrencias}
    linhas = sorted(o["linha"] for o in ocorrencias)
    return {"ocorrencias": len(ocorrencias), "mesmo_arquivo": len(arquivos) == 1,
            "linhas_seguidas": len(arquivos) == 1 and linhas == list(range(linhas[0], linhas[0] + len(linhas))),
            "colunas_diferentes": detalhe["colunas_diferentes"],
            "na_amostra_da_medicao_7": detalhe["na_amostra_da_medicao_7"]}


def _codificacao(perfil: dict) -> str:
    if not perfil["bytes_fora_do_ascii"]:
        return "só ASCII: compatível com latin-1 e com UTF-8"
    if perfil["valido_em_utf8"]:
        return "UTF-8 válido: contraria o latin-1 esperado"
    if perfil["bytes_de_controle_c1"]:
        return "um byte por caractere, com bytes de 0x80 a 0x9F: pode ser cp1252, não latin-1 puro"
    return "um byte por caractere, sem bytes de 0x80 a 0x9F: compatível com latin-1"


def resultado() -> None:
    manifesto = _ler_json(MANIFESTO, "baixar")
    conferencia = _ler_json(CONFERENCIA, "conferir")
    leitura_de_socios = _ler_json(SOCIOS_DA_AMOSTRA, "socios")
    repetidos_em_empresas = _ler_json(REPETIDOS, "repetidos")
    amostra = fornecedores_da_amostra()
    if len(amostra["fornecedores"]) != conferencia["amostra"]["fornecedores"]:
        raise MedicaoInterrompida("A amostra da medição 7 mudou depois do passo 'conferir'")
    classes = classificar_amostra(amostra, conferencia["amostra"]["natureza"], conferencia["amostra"]["opcao_mei"],
                                  leitura_de_socios["contagem"],
                                  repetidos=frozenset(conferencia["basicos_repetidos_em_empresas"]))
    descricao = {n["codigo"]: n["descricao"] for n in conferencia["Naturezas"]["tabela"]}
    classes["por_natureza"] = {codigo: {"descricao": descricao.get(codigo), **contagem}
                               for codigo, contagem in classes["por_natureza"].items()}

    m14 = json.loads(M14.read_text(encoding="utf-8"))
    etags_m14 = {a["nome"]: a["etag"] for a in m14["arquivos"]}
    listagem = manifesto["listagem"]
    baixados = [manifesto["arquivos"][nome] for nome in sorted(manifesto["arquivos"])]
    leiaute = {}
    for grupo, dados in (("Empresas", conferencia["Empresas"]), ("Simples", conferencia["Simples"]),
                         ("Socios", leitura_de_socios)):
        perfil = dados["perfil"]
        leiaute[grupo] = {"colunas": {"Empresas": 7, "Simples": 7, "Socios": 11}[grupo],
                          "codificacao": _codificacao(perfil), **perfil}
        if grupo != "Socios":
            leiaute[grupo]["cnpjs_basicos_repetidos"] = dados["cnpjs_basicos_repetidos"]
            leiaute[grupo]["arquivos"] = dados["arquivos"]
    if repetidos_em_empresas["repetidos"] != leiaute["Empresas"]["cnpjs_basicos_repetidos"]:
        raise MedicaoInterrompida("Os passos 'conferir' e 'repetidos' contaram repetições diferentes em Empresas")
    leiaute["Empresas"]["repetidos_sem_o_cnpj"] = [forma_da_repeticao(d) for d in repetidos_em_empresas["detalhe"]]
    leiaute["Empresas"]["teto_de_repetidos"] = conferencia["teto_de_repetidos"]

    requisicoes = {
        "downloads_e_listagem": sum(e["requisicoes_a_receita"] for e in manifesto["execucoes"]),
        "leitura_dos_socios": leitura_de_socios["requisicoes_a_receita"],
        "execucoes_do_passo_baixar": len(manifesto["execucoes"]),
    }
    # Aqui, "respostas usadas" são as requisições feitas à Receita; a amostra da medição 7 veio do cache.
    medicao = Medicao(Coletor(transporte=_sem_rede, transporte_em_fluxo=_sem_rede))
    medicao.respostas = requisicoes["downloads_e_listagem"] + requisicoes["leitura_dos_socios"]
    datas = [manifesto["listado_em"], *(r["baixado_em"] for r in baixados), *(a["lido_em"] for a in leitura_de_socios["arquivos"])]
    medicao.primeira, medicao.ultima = min(datas), max(datas)
    gravar("m15_cruzamento_do_cnpj", __doc__.splitlines()[0], medicao, {
        "tipo": "contagem nos arquivos inteiros do CNPJ de 2026-11; amostra da medição 7 (só do cache) para os fornecedores",
        "fonte": "Receita Federal, dados abertos do CNPJ, pasta Dados/Cadastros/CNPJ/2026-11 de arquivos.receitafederal.gov.br",
        "mes_de_referencia": MES,
        "listagem": {"feita_em": manifesto["listado_em"], "arquivos": len(listagem),
                     "bytes": sum(e["bytes"] or 0 for e in listagem),
                     "etags_iguais_aos_da_medicao_14": sum(1 for e in listagem if etags_m14.get(e["nome"]) == e["etag"])},
        "requisicoes_a_receita": requisicoes,
        "download": {
            "arquivos": [{k: r[k] for k in ("nome", "bytes", "etag", "modificado_em", "sha256", "bytes_descompactados",
                                            "segundos", "tentativas", "baixado_em")} for r in baixados],
            "bytes": sum(r["bytes"] for r in baixados),
            "bytes_descompactados": sum(r["bytes_descompactados"] for r in baixados),
            "segundos": round(sum(r["segundos"] for r in baixados), 1),
        },
        "conferencia_local": {"segundos": conferencia["segundos"], "memoria": conferencia["memoria"]},
        "leiaute": leiaute,
        "naturezas": {k: v for k, v in conferencia["Naturezas"].items() if k != "tabela"},
        "socios": {"arquivos": [{k: a[k] for k in ("nome", "bytes", "bytes_descompactados", "linhas", "segundos",
                                                    "tentativas")} for a in leitura_de_socios["arquivos"]],
                   "segundos": leitura_de_socios["segundos"],
                   "memoria_antes": leitura_de_socios["memoria_antes"],
                   "memoria_depois": leitura_de_socios["memoria_depois"],
                   "cnpjs_da_amostra_com_quadro": len(leitura_de_socios["contagem"])},
        "fornecedores_da_amostra_m07": {
            "linhas_da_amostra": amostra["linhas"],
            "fornecedores_com_linha_pj": sum(1 for dados in amostra["fornecedores"].values() if "PJ" in dados["tipos"]),
            "cnpjs_basicos": len(conferencia["amostra"]["interesse"]),
            "em_empresas": len(conferencia["amostra"]["natureza"]),
            "no_simples": len(conferencia["amostra"]["opcao_mei"]),
            **classes,
        },
        "ressalvas": [
            "A amostra da medição 7 cobre resultados de 2025-11 a 2026-10; o cadastro é o de 2026-11. "
            "Um fornecedor pode ter mudado de natureza, de opção pelo MEI ou de quadro de sócios entre as duas datas.",
            "A amostra é por conglomerado (dias e páginas): as proporções valem para a amostra, não para o acervo.",
            "A memória é a do processo inteiro do passo 'socios', medida pelo sistema operacional (pico do conjunto de trabalho no Windows).",
            "Os tempos dependem da conexão e da máquina em que o script rodou.",
            "A Receita não publica soma de verificação: o SHA-256 foi calculado aqui, no download.",
            "O formato de firma individual na razão social é a regra da privacidade (raiz do CNPJ no começo ou "
            "11 dígitos no fim): uma firma individual com outro formato não é pega por esse sinal.",
        ],
    })


PASSOS = {"baixar": baixar, "conferir": conferir, "repetidos": repetidos, "socios": socios, "resultado": resultado}


def main(argumentos=None) -> int:
    argumentos = list(sys.argv[1:] if argumentos is None else argumentos)
    if len(argumentos) != 1 or argumentos[0] not in PASSOS:
        print(f"Uso: python -m investigacao.m15_cruzamento_do_cnpj {{{'|'.join(PASSOS)}}}", file=sys.stderr)
        return 2
    try:
        PASSOS[argumentos[0]]()
    except (ErroDeColeta, ArquivoInvalido) as erro:
        # As mensagens de erro dizem arquivo, linha e colunas, nunca o conteúdo.
        print(f"Parado: {type(erro).__name__}: {erro}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
