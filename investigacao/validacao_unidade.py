"""Protocolo de validação independente do alerta de unidade ("unidade a conferir").

Implementa dimensionamento amostral com correção de população finita (FPC), sorteio
determinístico com tetos de concentração, cegamento estrito e sanitização determinística
(LGPD) para emissão da ficha do leitor, gravação restrita a diretórios fora de controle
de versão e apuração estatística com concordância (Kappa de Cohen), intervalos de Wilson,
limite superior binomial exato unilateral (Clopper-Pearson), estimadores estratificados
ponderados e portões de decisão.

Não faz requisições de rede e não altera regras de `observatorio/precos.py`.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path

from investigacao import amostra, comum, conferencia_dos_precos, estatistica
from investigacao import m09_prova_de_conceito as m09
from investigacao import m13_causas_de_valor_atipico as m13
from investigacao.texto import url_segura
from observatorio import fornecedores, precos
from observatorio import retiradas as modulo_retiradas

ESTRATO_PECA = "peca"
ESTRATO_LOTE = "lote"
ESTRATO_ATIPICO_SEM_AVISO = "atipico_sem_aviso"
ESTRATO_CONTROLE = "controle"
ESTRATOS = (ESTRATO_PECA, ESTRATO_LOTE, ESTRATO_ATIPICO_SEM_AVISO, ESTRATO_CONTROLE)

PLANOS = {
    "enxuto": {"n0": 60, "controle": 60},
    "rigoroso": {"n0": 97, "controle": 100},
}

CAUSAS = m13.CAUSAS_POSSIVEIS
INDISPONIVEL = "indisponível na fonte"
CAUSAS_COM_INDISPONIVEL = (*CAUSAS, INDISPONIVEL)
SUBTIPOS_UNIDADE = ("peca_em_embalagem", "lote_qtd_1", "outra_unidade")

Z_95 = 1.96
ALFA_95 = 0.05
MINIMO_KAPPA_BINARIO = 0.70
TETO_INCONCLUSIVOS_POR_ESTRATO = 0.25
TETO_INDEVIDO_MANTER = 0.10
TETO_WILSON_SUP_MANTER = 0.15
TETO_CONTROLE_MANTER = 0.05
LIMIAR_RECALIBRAR_PONTO = 0.15
LIMIAR_RECALIBRAR_INF = 0.10
LIMIAR_QTD_MAIOR_1_ACIMA_MEDIANA = 0.20
MINIMO_PARES_KAPPA_SUBTIPOS = 10

ROTULO_SORTEIO = "validacao-unidade"
ROTULO_ORDEM_LEITURA = "ordem-leitura"
MARCADOR_OMITIDO = "[omitido]"

CAMPOS_FICHA_LEITOR = (
    "id_amostra",
    "codigo",
    "pdm",
    "classe",
    "descricao_catalogo",
    "nome_do_pdm",
    "nome_da_classe",
    "unidade",
    "capacidade",
    "quantidade",
    "preco",
    "data",
    "uf",
    "esfera",
    "grupo_n",
    "grupo_mediana",
    "original_modulo",
    "original_descricao",
    "original_unidade",
    "original_quantidade",
    "original_valor_unitario_estimado",
    "original_quantidade_resultado",
    "original_valor_unitario_resultado",
    "original_valor_total_resultado",
    "original_situacao",
    "descricao_na_pesquisa_de_precos",
    "objeto_da_compra",
    "marca",
    "link_pncp",
    "link_compras_gov_br",
)

CAMPOS_TEXTUAIS_VISIVEIS = (
    "marca",
    "descricao_na_pesquisa_de_precos",
    "objeto_da_compra",
    "original_descricao",
    "original_unidade",
    "original_situacao",
    "descricao_catalogo",
    "nome_do_pdm",
    "nome_da_classe",
)

_CAMPOS_FICHA_CONJUNTO = frozenset(CAMPOS_FICHA_LEITOR)
_CAMPOS_ORIGINAIS_CURTOS = (
    "modulo",
    "descricao",
    "unidade",
    "quantidade",
    "valor_unitario_estimado",
    "quantidade_resultado",
    "valor_unitario_resultado",
    "valor_total_resultado",
    "situacao",
)

# Padrões determinísticos derivados diretamente de `observatorio/fornecedores.py`; o de CPF é o de `privacidade.FORMA_DE_CPF`.
# Versões ASCII sem distinção de caixa garantem redação também de CNPJ alfanumérico em minúsculas.
_RE_CNPJ_NO_TEXTO = re.compile(fornecedores._CNPJ_NO_TEXTO.pattern, re.ASCII | re.IGNORECASE)
_RE_RAIZ_PONTUADA = re.compile(fornecedores._RAIZ_PONTUADA.pattern, re.ASCII | re.IGNORECASE)
_RE_FORMA_DE_CPF = fornecedores._FORMA_DE_CPF
_RE_ONZE_DIGITOS = fornecedores._ONZE_DIGITOS
_RE_CONTROLE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


class DadoProtegidoNaFicha(RuntimeError):
    """A varredura bloqueante detectou dado protegido na ficha do leitor."""


def _validar_inteiro_nao_negativo(valor, nome: str) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 0:
        raise ValueError(f"{nome} deve ser inteiro maior ou igual a zero")
    return valor


def _validar_inteiro_positivo(valor, nome: str) -> int:
    if isinstance(valor, bool) or not isinstance(valor, int) or valor < 1:
        raise ValueError(f"{nome} deve ser inteiro maior ou igual a 1")
    return valor


def _teto_fracao(numerador: int, denominador: int) -> int:
    """Teto inteiro exato de numerador / denominador para inteiros não negativos e denominador > 0."""
    return (numerador + denominador - 1) // denominador


# ---------- 1. Exclusões de contaminação ----------

def exclusoes_padrao(
    itens_excluidos: Iterable[str] = (),
    compras_excluidas: Iterable[str] = (),
    codigos_excluidos: Iterable[int] = (),
    linhas_conferencia: Iterable[dict] | None = None,
    causas_conferencia: set[tuple[str, float]] | None = None,
) -> dict[str, frozenset]:
    """Conjunto padrão de exclusões de contaminação (itens, compras e códigos).

    Inclui os 56 `idCompraItem` e os prefixos de compra (`id[:17]`) registrados em
    `investigacao/m13_causas_de_valor_atipico.CAUSAS`. Quando `linhas_conferencia` é
    fornecida em memória, inclui também os itens e compras selecionados por
    `investigacao/conferencia_dos_precos.selecionar`, sem acessar rede ou CSV.
    """
    itens = {str(chave) for chave in m13.CAUSAS}
    compras = {chave[:17] for chave in itens}
    codigos: set[int] = set()

    if linhas_conferencia is not None:
        copias_conf = [dict(linha) for linha in linhas_conferencia]
        if copias_conf and any("valor_atipico" not in linha or "motivo_da_unidade" not in linha for linha in copias_conf):
            precos.marcar(copias_conf)
        selecionadas = conferencia_dos_precos.selecionar(copias_conf, causas_conferencia or set())
        for linha in selecionadas:
            item = str(linha["item"])
            itens.add(item)
            compras.add(str(linha.get("compra") or item[:17]))

    for item in itens_excluidos:
        itens.add(str(item))
    for compra in compras_excluidas:
        compras.add(str(compra))
    for codigo in codigos_excluidos:
        codigos.add(_validar_inteiro_nao_negativo(codigo, "codigo_excluido"))

    return {
        "itens": frozenset(itens),
        "compras": frozenset(compras),
        "codigos": frozenset(codigos),
    }


# ---------- 2. Dimensionamento amostral com FPC ----------

def tamanho_do_estrato(n_populacao: int, n_alvo: int, usar_fpc: bool = True) -> dict:
    """Dimensiona amostra principal e fila de reserva de um estrato, com censo e FPC.

    - Censo (`n_h = N_h`, `censo = True`, `reserva = 0`, `tetos_relaxados = True`) quando `N_h <= n_alvo`.
    - Quando `N_h > n_alvo` e `usar_fpc=True`: `n_h = ceil(n_alvo / (1 + (n_alvo - 1) / N_h))`,
      calculado em aritmética inteira exata `ceil(n_alvo * N_h / (N_h + n_alvo - 1))`.
    - Quando `N_h > n_alvo` e `usar_fpc=False` (estrato controle): `n_h = min(N_h, n_alvo)`.
    - Fora de censo, reserva = `min(max(10, ceil(0.20 * n_h)), N_h - n_h)`.
    """
    n_pop = _validar_inteiro_nao_negativo(n_populacao, "n_populacao")
    alvo = _validar_inteiro_positivo(n_alvo, "n_alvo")
    if n_pop <= alvo:
        return {
            "populacao": n_pop,
            "alvo": alvo,
            "usar_fpc": bool(usar_fpc),
            "n_h": n_pop,
            "reserva": 0,
            "censo": True,
            "tetos_relaxados": True,
        }
    if usar_fpc:
        n_h = _teto_fracao(alvo * n_pop, n_pop + alvo - 1)
    else:
        n_h = min(n_pop, alvo)
    reserva = min(max(10, _teto_fracao(n_h, 5)), n_pop - n_h)
    return {
        "populacao": n_pop,
        "alvo": alvo,
        "usar_fpc": bool(usar_fpc),
        "n_h": n_h,
        "reserva": reserva,
        "censo": False,
        "tetos_relaxados": False,
    }


# ---------- 3. Sanitização LGPD, cegamento e sorteio determinístico ----------

def _normalizar_texto(valor) -> str | None:
    if valor is None:
        return None
    texto = _RE_CONTROLE.sub("", str(valor))
    limpo = " ".join(texto.split())
    return limpo or None


def redigir_texto(valor: str | None) -> str | None:
    """Redige determinísticamente CNPJ (numérico ou alfanumérico), CPF, raiz pontuada e 11+ dígitos."""
    texto = _normalizar_texto(valor)
    if texto is None:
        return None
    # Ordem: CNPJ completo (14) -> CPF (11) -> raiz pontuada (8) -> 11+ dígitos com separadores.
    texto = _RE_CNPJ_NO_TEXTO.sub(MARCADOR_OMITIDO, texto)
    texto = _RE_FORMA_DE_CPF.sub(MARCADOR_OMITIDO, texto)
    texto = _RE_RAIZ_PONTUADA.sub(MARCADOR_OMITIDO, texto)
    texto = _RE_ONZE_DIGITOS.sub(MARCADOR_OMITIDO, texto)
    return texto


def _sanear_campo_textual(valor: str | None, guarda: fornecedores.Guarda, *, omitir_como_none: bool = False) -> str | None:
    bruto = _normalizar_texto(valor)
    if bruto is None:
        return None
    if omitir_como_none and (guarda.achado(bruto) is not None or guarda.traz_nome(bruto)):
        return None
    texto = redigir_texto(bruto)
    if texto is None:
        return None
    if guarda.achado(texto) is not None or guarda.traz_nome(texto):
        if omitir_como_none:
            return None
        if guarda.achado(MARCADOR_OMITIDO) is not None or guarda.traz_nome(MARCADOR_OMITIDO):
            return None
        return MARCADOR_OMITIDO
    return texto


def verificar_ficha_lgpd(ficha: list[dict], guarda: fornecedores.Guarda) -> None:
    """Varredura bloqueante de cegamento e LGPD sobre cada linha e sobre a ficha serializada.

    As mensagens de erro nunca reproduzem o conteúdo sensível encontrado.
    """
    for indice, linha in enumerate(ficha, 1):
        chaves = set(linha.keys())
        extras = sorted(chaves - _CAMPOS_FICHA_CONJUNTO)
        if extras:
            raise DadoProtegidoNaFicha(
                f"Ficha #{indice} contém campos fora da lista autorizada de cegamento: {', '.join(extras)}"
            )
        faltantes = sorted(_CAMPOS_FICHA_CONJUNTO - chaves)
        if faltantes:
            raise DadoProtegidoNaFicha(
                f"Ficha #{indice} sem campos obrigatórios da ficha do leitor: {', '.join(faltantes)}"
            )
        id_amostra = linha.get("id_amostra") or f"#{indice}"
        for campo, valor in linha.items():
            if isinstance(valor, str):
                achado = guarda.achado(valor)
                if achado is not None:
                    raise DadoProtegidoNaFicha(
                        f"Dado protegido ({achado}) bloqueado na ficha {id_amostra}, campo '{campo}'."
                    )
                if guarda.traz_nome(valor):
                    raise DadoProtegidoNaFicha(
                        f"Dado protegido (nome) bloqueado na ficha {id_amostra}, campo '{campo}'."
                    )
                if campo in CAMPOS_TEXTUAIS_VISIVEIS and (
                    _RE_CNPJ_NO_TEXTO.search(valor)
                    or _RE_FORMA_DE_CPF.search(valor)
                    or _RE_RAIZ_PONTUADA.search(valor)
                    or _RE_ONZE_DIGITOS.search(valor)
                ):
                    raise DadoProtegidoNaFicha(
                        f"Dado protegido (documento) bloqueado na ficha {id_amostra}, campo '{campo}'."
                    )
    serializado = json.dumps(ficha, ensure_ascii=False)
    achado_geral = guarda.achado(serializado)
    if achado_geral is not None:
        raise DadoProtegidoNaFicha(
            f"Dado protegido ({achado_geral}) detectado na varredura final da ficha serializada."
        )
    if guarda.traz_nome(serializado):
        raise DadoProtegidoNaFicha(
            "Dado protegido (nome) detectado na varredura final da ficha serializada."
        )


def chave_de_orgao(linha: Mapping) -> tuple[tuple[str, str], str]:
    """Chave tipada de órgão com fallback determinístico: orgao -> uasg -> compra."""
    orgao = linha.get("orgao")
    if orgao is not None and not isinstance(orgao, bool) and str(orgao).strip() != "":
        return ("orgao", str(orgao).strip()), "orgao"
    uasg = linha.get("uasg")
    if uasg is not None and str(uasg).strip() != "":
        return ("uasg", str(uasg).strip()), "uasg"
    compra = str(linha.get("compra") or str(linha["item"])[:17])
    return ("compra", compra), "compra"


def _estrato_da_linha(linha: Mapping) -> str:
    motivo = linha.get("motivo_da_unidade")
    if motivo == precos.PECA:
        return ESTRATO_PECA
    if motivo == precos.LOTE:
        return ESTRATO_LOTE
    if linha.get("unidade_a_conferir"):
        raise ValueError(f"Motivo de unidade desconhecido: {motivo!r}")
    if linha.get("valor_atipico"):
        return ESTRATO_ATIPICO_SEM_AVISO
    return ESTRATO_CONTROLE


def _buscar_original(originais: Mapping | None, linha: Mapping) -> Mapping:
    if not originais:
        return {}
    item = linha["item"]
    registro = linha["registro"]
    for chave in (item, registro, str(registro)):
        if chave in originais and originais[chave] is not None:
            return originais[chave]
    return {}


def _registros_para_fornecedores(
    copias: list[dict],
    registros: Mapping[int, dict] | Iterable[dict] | None,
    originais: Mapping | None,
) -> dict[int, dict]:
    if registros is not None:
        if isinstance(registros, Mapping):
            por_id = {int(chave): dict(valor) for chave, valor in registros.items()}
        else:
            por_id = {int(reg["idItemCompra"]): dict(reg) for reg in registros}
        faltantes = [linha["registro"] for linha in copias if linha["registro"] not in por_id]
        if faltantes:
            raise ValueError("Há linhas sem registro correspondente em `registros`")
        return por_id

    sinteticos: dict[int, dict] = {}
    for linha in copias:
        info = _buscar_original(originais, linha)
        ni = (
            linha["niFornecedor"]
            if "niFornecedor" in linha
            else info.get("niFornecedor", linha.get("fornecedor_documento"))
        )
        nome = (
            linha["nomeFornecedor"]
            if "nomeFornecedor" in linha
            else info.get("nomeFornecedor", linha.get("fornecedor_nome"))
        )
        sinteticos[linha["registro"]] = {
            "idItemCompra": linha["registro"],
            "idCompraItem": linha["item"],
            "dataCompra": linha.get("data"),
            "niFornecedor": ni,
            "nomeFornecedor": nome,
            "tipoPessoa": linha.get("tipoPessoa", info.get("tipoPessoa")),
            "naturezaJuridicaId": linha.get("naturezaJuridicaId", info.get("naturezaJuridicaId")),
        }
    return sinteticos


def _campo_original(info: Mapping, nome_curto: str):
    chave_longa = f"original_{nome_curto}"
    if chave_longa in info:
        return info[chave_longa]
    aninhado = info.get("original")
    if isinstance(aninhado, Mapping):
        if chave_longa in aninhado:
            return aninhado[chave_longa]
        if nome_curto in aninhado:
            return aninhado[nome_curto]
    if nome_curto in info:
        return info[nome_curto]
    return None


def _montar_ficha_e_gabarito(
    id_amostra: str,
    linha: dict,
    estrato: str,
    resumo_grupo: dict,
    originais: Mapping | None,
    registros_brutos: Mapping[int, dict],
    guarda: fornecedores.Guarda,
) -> tuple[dict, dict]:
    info = _buscar_original(originais, linha)
    bruto = registros_brutos.get(linha["registro"], {})
    compra = str(linha.get("compra") or str(linha["item"])[:17])

    desc_pesquisa = (
        info.get("descricao_na_pesquisa_de_precos")
        or info.get("descricaoDetalhadaItem")
        or info.get("descricaoItem")
        or bruto.get("descricaoDetalhadaItem")
        or bruto.get("descricaoItem")
        or linha.get("descricao")
    )
    objeto = info.get("objeto_da_compra") or info.get("objetoCompra") or bruto.get("objetoCompra")

    link_pncp_bruto = info.get("link_pncp")
    if link_pncp_bruto is None and isinstance(info.get("original"), Mapping):
        link_pncp_bruto = info["original"].get("link_pncp")
    if link_pncp_bruto is None and info.get("numeroControlePNCPCompra"):
        link_pncp_bruto = m13.link_do_pncp(info["numeroControlePNCPCompra"])
    link_pncp = url_segura(link_pncp_bruto, ("pncp.gov.br",)) if link_pncp_bruto else None

    if "link_compras_gov_br" in info:
        link_compras_bruto = info["link_compras_gov_br"]
    else:
        link_compras_bruto = m09.link_da_compra({"idCompraItem": linha["item"]})
    link_compras = url_segura(link_compras_bruto, (m09.DOMINIO_DA_COMPRA,)) if link_compras_bruto else None

    ficha = {
        "id_amostra": id_amostra,
        "codigo": linha["codigo"],
        "pdm": linha.get("pdm"),
        "classe": linha.get("classe"),
        "descricao_catalogo": _sanear_campo_textual(linha.get("descricao"), guarda),
        "nome_do_pdm": _sanear_campo_textual(linha.get("nome_do_pdm"), guarda),
        "nome_da_classe": _sanear_campo_textual(linha.get("nome_da_classe"), guarda),
        "unidade": linha["unidade"],
        "capacidade": linha.get("capacidade"),
        "quantidade": linha.get("quantidade"),
        "preco": linha["preco"],
        "data": linha.get("data"),
        "uf": linha.get("uf"),
        "esfera": linha.get("esfera"),
        "grupo_n": resumo_grupo["grupo_n"],
        "grupo_mediana": resumo_grupo["grupo_mediana"],
        "original_modulo": _campo_original(info, "modulo"),
        "original_descricao": _sanear_campo_textual(_campo_original(info, "descricao"), guarda),
        "original_unidade": _sanear_campo_textual(_campo_original(info, "unidade"), guarda),
        "original_quantidade": _campo_original(info, "quantidade"),
        "original_valor_unitario_estimado": _campo_original(info, "valor_unitario_estimado"),
        "original_quantidade_resultado": _campo_original(info, "quantidade_resultado"),
        "original_valor_unitario_resultado": _campo_original(info, "valor_unitario_resultado"),
        "original_valor_total_resultado": _campo_original(info, "valor_total_resultado"),
        "original_situacao": _sanear_campo_textual(_campo_original(info, "situacao"), guarda),
        "descricao_na_pesquisa_de_precos": _sanear_campo_textual(desc_pesquisa, guarda),
        "objeto_da_compra": _sanear_campo_textual(objeto, guarda),
        "marca": _sanear_campo_textual(linha.get("marca"), guarda, omitir_como_none=True),
        "link_pncp": link_pncp,
        "link_compras_gov_br": link_compras,
    }

    mediana = resumo_grupo["grupo_mediana"]
    quantidade = linha.get("quantidade")
    gabarito = {
        "registro": linha["registro"],
        "item": linha["item"],
        "compra": compra,
        "estrato": estrato,
        "unidade_a_conferir": bool(linha["unidade_a_conferir"]),
        "motivo_da_unidade": linha["motivo_da_unidade"],
        "valor_atipico": bool(linha["valor_atipico"]),
        "acima_da_mediana": bool(linha["preco"] > mediana),
        "quantidade_maior_que_1": bool(quantidade is not None and quantidade > 1),
    }
    return ficha, gabarito


def _resumo_concentracao(linhas: list[dict]) -> dict:
    if not linhas:
        return {"max_por_compra": 0, "max_por_orgao": 0, "max_por_grupo": 0}
    compras = Counter(str(linha.get("compra") or str(linha["item"])[:17]) for linha in linhas)
    orgaos = Counter(chave_de_orgao(linha)[0] for linha in linhas)
    grupos = Counter((linha["codigo"], linha["unidade"]) for linha in linhas)
    return {
        "max_por_compra": max(compras.values()),
        "max_por_orgao": max(orgaos.values()),
        "max_por_grupo": max(grupos.values()),
    }


def preparar_amostra(
    linhas: Iterable[dict],
    semente: int,
    plano: str = "enxuto",
    cadastro: fornecedores.CadastroDoMes = fornecedores.SEM_CADASTRO,
    retiradas: modulo_retiradas.Retiradas = modulo_retiradas.NENHUMA,
    originais: Mapping | None = None,
    itens_excluidos: Iterable[str] = (),
    compras_excluidas: Iterable[str] = (),
    codigos_excluidos: Iterable[int] = (),
    *,
    registros: Mapping[int, dict] | Iterable[dict] | None = None,
    incluir_exclusoes_padrao: bool = True,
    linhas_conferencia: Iterable[dict] | None = None,
    causas_conferencia: set[tuple[str, float]] | None = None,
) -> dict:
    """Sorteia amostra estratificada determinística e monta ficha cega saneada + gabarito.

    Nunca muta `linhas`, `registros` nem `originais`. Confere `retiradas.conferir` e aplica
    sanitização LGPD em 4 etapas (retiradas, `fornecedores.aplicar`, redação determinística
    e varredura bloqueante com `fornecedores.Guarda`).
    """
    if plano not in PLANOS:
        raise ValueError(f"Plano desconhecido: {plano!r}. Use um de {tuple(PLANOS)}")
    if isinstance(semente, bool) or not isinstance(semente, int):
        raise ValueError("semente deve ser um inteiro")

    # Etapa 1 de LGPD: conferir histórico privado de retiradas antes de qualquer emissão.
    modulo_retiradas.conferir(retiradas)

    # Cópia defensiva das linhas para jamais mutar a entrada do chamador.
    copias = [dict(linha) for linha in linhas]
    chaves_registro = [linha["registro"] for linha in copias]
    if len(set(chaves_registro)) != len(chaves_registro):
        raise ValueError("Há registros duplicados na entrada (`registro` deve ser único)")

    # Marca defensivamente usando a regra oficial sem alterá-la e calcula resumo dos grupos.
    precos.marcar(copias)
    resumos_de_grupo: dict[tuple[int, str], dict] = {}
    for chave_grupo, grupo in precos.por_grupo(copias).items():
        precos_comp = [linha["preco"] for linha in grupo if precos.comparavel(linha)]
        if len(precos_comp) >= estatistica.MINIMO_PARA_REGRA:
            resumos_de_grupo[chave_grupo] = {
                "grupo_n": len(precos_comp),
                "grupo_mediana": estatistica.resumo(precos_comp)["mediana"],
            }

    # Etapa 2 de LGPD: mascaramento de fornecedores, marca_identifica e construção da Guarda.
    registros_por_id = _registros_para_fornecedores(copias, registros, originais)
    info_fornecedores = fornecedores.aplicar(copias, registros_por_id, cadastro=cadastro, retiradas=retiradas)
    guarda = info_fornecedores.guarda

    if incluir_exclusoes_padrao:
        excluidos = exclusoes_padrao(
            itens_excluidos=itens_excluidos,
            compras_excluidas=compras_excluidas,
            codigos_excluidos=codigos_excluidos,
            linhas_conferencia=linhas_conferencia,
            causas_conferencia=causas_conferencia,
        )
    else:
        excluidos = {
            "itens": frozenset(str(x) for x in itens_excluidos),
            "compras": frozenset(str(x) for x in compras_excluidas),
            "codigos": frozenset(_validar_inteiro_nao_negativo(c, "codigo_excluido") for c in codigos_excluidos),
        }

    # Filtragem da população elegível e contagem de excluídos por motivo.
    excluidos_por_motivo: Counter[str] = Counter()
    elegiveis_por_estrato: dict[str, list[dict]] = {estrato: [] for estrato in ESTRATOS}
    fallbacks_pop: Counter[str] = Counter()

    for linha in copias:
        if not precos.comparavel(linha):
            excluidos_por_motivo["nao_comparavel"] += 1
            continue
        if (linha["codigo"], linha["unidade"]) not in resumos_de_grupo or linha.get("unidade_a_conferir") is None:
            excluidos_por_motivo["grupo_abaixo_do_minimo"] += 1
            continue
        if linha["codigo"] in excluidos["codigos"]:
            excluidos_por_motivo["codigo_excluido"] += 1
            continue
        item = str(linha["item"])
        compra = str(linha.get("compra") or item[:17])
        if item in excluidos["itens"]:
            excluidos_por_motivo["item_excluido"] += 1
            continue
        if compra in excluidos["compras"]:
            excluidos_por_motivo["compra_excluida"] += 1
            continue

        estrato = _estrato_da_linha(linha)
        elegiveis_por_estrato[estrato].append(linha)
        _, nivel = chave_de_orgao(linha)
        fallbacks_pop[nivel] += 1

    # Ordenação canônica, embaralhamento determinístico por estrato e seleção com tetos.
    config_plano = PLANOS[plano]
    populacao_por_estrato: dict[str, int] = {}
    dimensionamento: dict[str, dict] = {}
    titulares_com_estrato: list[tuple[dict, str]] = []
    reservas_por_estrato: dict[str, list[dict]] = {estrato: [] for estrato in ESTRATOS}

    for estrato in ESTRATOS:
        candidatos = sorted(elegiveis_por_estrato[estrato], key=precos.ordem)
        populacao_por_estrato[estrato] = len(candidatos)
        amostra.gerador(semente, ROTULO_SORTEIO, estrato).shuffle(candidatos)

        usar_fpc = estrato != ESTRATO_CONTROLE
        n_alvo = config_plano["controle"] if estrato == ESTRATO_CONTROLE else config_plano["n0"]
        dim = tamanho_do_estrato(len(candidatos), n_alvo, usar_fpc=usar_fpc)
        n_h, r_h = dim["n_h"], dim["reserva"]

        if dim["censo"]:
            titulares = list(candidatos)
            reserva: list[dict] = []
            teto_grupo = None
        else:
            teto_grupo = max(2, _teto_fracao(n_h, 10))
            titulares = []
            reserva = []
            por_compra: Counter[str] = Counter()
            por_orgao: Counter[tuple[str, str]] = Counter()
            por_grupo: Counter[tuple[int, str]] = Counter()

            for linha in candidatos:
                if len(titulares) >= n_h and len(reserva) >= r_h:
                    break
                compra = str(linha.get("compra") or str(linha["item"])[:17])
                orgao_chave, _ = chave_de_orgao(linha)
                grupo_chave = (linha["codigo"], linha["unidade"])
                if por_compra[compra] >= 1 or por_orgao[orgao_chave] >= 2 or por_grupo[grupo_chave] >= teto_grupo:
                    continue
                por_compra[compra] += 1
                por_orgao[orgao_chave] += 1
                por_grupo[grupo_chave] += 1
                if len(titulares) < n_h:
                    titulares.append(linha)
                else:
                    reserva.append(linha)

        titulares_com_estrato.extend((linha, estrato) for linha in titulares)
        reservas_por_estrato[estrato] = reserva
        dimensionamento[estrato] = {
            **dim,
            "teto_por_compra": None if dim["censo"] else 1,
            "teto_por_orgao": None if dim["censo"] else 2,
            "teto_por_grupo": teto_grupo,
            "selecionados": len(titulares),
            "reserva_selecionada": len(reserva),
            "concentracao_titulares": _resumo_concentracao(titulares),
            "concentracao_total": _resumo_concentracao(titulares + reserva),
        }

    # Embaralhamento cego da ordem de leitura dos titulares dos 4 estratos.
    titulares_com_estrato.sort(key=lambda par: precos.ordem(par[0]))
    amostra.gerador(semente, ROTULO_SORTEIO, ROTULO_ORDEM_LEITURA).shuffle(titulares_com_estrato)

    ficha_leitor: list[dict] = []
    gabarito: dict[str, dict] = {}
    fallbacks_amostra: Counter[str] = Counter()

    for indice, (linha, estrato) in enumerate(titulares_com_estrato, 1):
        id_amostra = f"AMOSTRA-{indice:03d}"
        resumo_grupo = resumos_de_grupo[(linha["codigo"], linha["unidade"])]
        ficha, gab = _montar_ficha_e_gabarito(
            id_amostra, linha, estrato, resumo_grupo, originais, registros_por_id, guarda
        )
        ficha_leitor.append(ficha)
        gabarito[id_amostra] = gab
        _, nivel = chave_de_orgao(linha)
        fallbacks_amostra[nivel] += 1

    ficha_reserva: list[dict] = []
    gabarito_reserva: dict[str, dict] = {}
    for estrato in ESTRATOS:
        for indice, linha in enumerate(reservas_por_estrato[estrato], 1):
            id_reserva = f"RESERVA-{estrato}-{indice:03d}"
            resumo_grupo = resumos_de_grupo[(linha["codigo"], linha["unidade"])]
            ficha, gab = _montar_ficha_e_gabarito(
                id_reserva, linha, estrato, resumo_grupo, originais, registros_por_id, guarda
            )
            ficha_reserva.append(ficha)
            gabarito_reserva[id_reserva] = gab

    # Etapa 4 de LGPD: varredura bloqueante final sobre ficha do leitor e ficha de reserva.
    verificar_ficha_lgpd(ficha_leitor, guarda)
    verificar_ficha_lgpd(ficha_reserva, guarda)

    return {
        "semente": semente,
        "plano": plano,
        "ficha_leitor": ficha_leitor,
        "ficha_reserva": ficha_reserva,
        "gabarito": gabarito,
        "gabarito_reserva": gabarito_reserva,
        "populacao_por_estrato": populacao_por_estrato,
        "dimensionamento": dimensionamento,
        "excluidos_por_motivo": dict(sorted(excluidos_por_motivo.items())),
        "fallbacks_de_orgao": {
            "populacao": {nivel: fallbacks_pop[nivel] for nivel in ("orgao", "uasg", "compra")},
            "amostra": {nivel: fallbacks_amostra[nivel] for nivel in ("orgao", "uasg", "compra")},
        },
    }


def gravar_artefatos_locais(pasta: Path | str, resultado: Mapping) -> dict[str, Path]:
    """Grava ficha do leitor, reserva, gabarito e metadados somente fora de pastas versionadas."""
    destino = Path(pasta)
    if comum.em_pasta_versionada(destino):
        raise ValueError(
            "Recusado gravar artefatos da validação em pasta versionada; use dados/ ou diretório fora de repositórios."
        )
    # Defesa extra de cegamento antes de gravar em disco.
    for chave_ficha in ("ficha_leitor", "ficha_reserva"):
        for linha in resultado.get(chave_ficha, ()):
            if set(linha.keys()) != _CAMPOS_FICHA_CONJUNTO:
                raise DadoProtegidoNaFicha(f"Artefato '{chave_ficha}' fora do contrato estrito de cegamento.")

    destino.mkdir(parents=True, exist_ok=True)
    arquivos = {
        "ficha_leitor": resultado["ficha_leitor"],
        "ficha_reserva": resultado.get("ficha_reserva", []),
        "gabarito": {
            "gabarito": resultado["gabarito"],
            "gabarito_reserva": resultado.get("gabarito_reserva", {}),
        },
        "metadados": {
            "semente": resultado.get("semente"),
            "plano": resultado.get("plano"),
            "populacao_por_estrato": resultado.get("populacao_por_estrato"),
            "dimensionamento": resultado.get("dimensionamento"),
            "excluidos_por_motivo": resultado.get("excluidos_por_motivo"),
            "fallbacks_de_orgao": resultado.get("fallbacks_de_orgao"),
        },
    }
    caminhos: dict[str, Path] = {}
    for nome, conteudo in arquivos.items():
        caminho = destino / f"{nome}.json"
        texto = json.dumps(conteudo, ensure_ascii=False, indent=2) + "\n"
        caminho.write_text(texto, encoding="utf-8", newline="\n")
        caminhos[nome] = caminho
    return caminhos


# ---------- 4. Estatística: Wilson, Clopper-Pearson, Kappa e estratificação ----------

def _wilson_continuo(proporcao: float, n: float, z: float = Z_95) -> tuple[float, float] | None:
    if n <= 0:
        return None
    z2 = z * z
    denom = 1.0 + z2 / n
    centro = (proporcao + z2 / (2.0 * n)) / denom
    termo = max(0.0, proporcao * (1.0 - proporcao) / n + z2 / (4.0 * n * n))
    margem = z * math.sqrt(termo) / denom
    return max(0.0, centro - margem), min(1.0, centro + margem)


def intervalo_wilson(acertos: int, total: int, z: float = Z_95) -> tuple[float, float] | None:
    """Intervalo de confiança bilateral de Wilson (padrão 95%, z=1,96)."""
    k = _validar_inteiro_nao_negativo(acertos, "acertos")
    n = _validar_inteiro_nao_negativo(total, "total")
    if k > n:
        raise ValueError("acertos não pode exceder total")
    if n == 0:
        return None
    return _wilson_continuo(k / n, float(n), z=z)


def _cauda_inferior_binomial(k: int, n: int, p: float) -> float:
    """Calcula P(X <= k) para X ~ Binomial(n, p) em espaço logarítmico sem overflow."""
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 0.0
    log_p = math.log(p)
    log_q = math.log1p(-p)
    lg_n1 = math.lgamma(n + 1)
    soma = 0.0
    for i in range(k + 1):
        log_termo = lg_n1 - math.lgamma(i + 1) - math.lgamma(n - i + 1) + i * log_p + (n - i) * log_q
        soma += math.exp(log_termo)
    return soma


def limite_superior_binomial_exato(acertos: int, total: int, alfa: float = ALFA_95) -> float | None:
    """Limite superior binomial exato unilateral (Clopper-Pearson) ao nível 1 - alfa."""
    k = _validar_inteiro_nao_negativo(acertos, "acertos")
    n = _validar_inteiro_nao_negativo(total, "total")
    if k > n:
        raise ValueError("acertos não pode exceder total")
    if not (0.0 < alfa < 1.0):
        raise ValueError("alfa deve estar entre 0 e 1")
    if n == 0:
        return None
    if k == n:
        return 1.0
    if k == 0:
        return 1.0 - alfa ** (1.0 / n)

    baixo, alto = 0.0, 1.0
    for _ in range(100):
        meio = (baixo + alto) / 2.0
        if _cauda_inferior_binomial(k, n, meio) > alfa:
            baixo = meio
        else:
            alto = meio
    return (baixo + alto) / 2.0


def kappa_de_cohen(pares: list[tuple[str, str]], categorias: tuple[str, ...]) -> dict:
    """Concordância bruta, Kappa de Cohen e matriz de confusão.

    No caso degenerado `p_e == 1.0` (todos os pares numa única categoria em ambos os leitores),
    evita divisão por zero e devolve `kappa = None` com `degenerado = True`.
    """
    matriz = {cat_a: {cat_b: 0 for cat_b in categorias} for cat_a in categorias}
    for a, b in pares:
        if a not in matriz or b not in matriz[a]:
            raise ValueError(f"Categoria fora da matriz esperada: ({a!r}, {b!r})")
        matriz[a][b] += 1
    n = len(pares)
    if n == 0:
        return {
            "n": 0,
            "acordos": 0,
            "concordancia_bruta": None,
            "p_esperado": None,
            "kappa": None,
            "degenerado": False,
            "matriz": matriz,
        }
    acordos = sum(matriz[cat][cat] for cat in categorias)
    p_o = acordos / n
    p_e = 0.0
    for cat in categorias:
        marg_a = sum(matriz[cat].values()) / n
        marg_b = sum(matriz[outra][cat] for outra in categorias) / n
        p_e += marg_a * marg_b
    if abs(1.0 - p_e) <= 1e-15:
        return {
            "n": n,
            "acordos": acordos,
            "concordancia_bruta": p_o,
            "p_esperado": 1.0,
            "kappa": None,
            "degenerado": True,
            "matriz": matriz,
        }
    return {
        "n": n,
        "acordos": acordos,
        "concordancia_bruta": p_o,
        "p_esperado": p_e,
        "kappa": (p_o - p_e) / (1.0 - p_e),
        "degenerado": False,
        "matriz": matriz,
    }


def _extrair_leitura(registro_leitura: Mapping, origem: str, id_amostra: str, *, aceitar_sufixo_final: bool = False) -> tuple[str, str | None]:
    if not isinstance(registro_leitura, Mapping):
        raise ValueError(f"Leitura inválida em {origem} para {id_amostra}")
    if aceitar_sufixo_final and "causa_final" in registro_leitura:
        if "causa" in registro_leitura and registro_leitura["causa"] != registro_leitura["causa_final"]:
            raise ValueError(f"Causa divergente entre 'causa' e 'causa_final' em {origem} ({id_amostra})")
        causa = registro_leitura["causa_final"]
    else:
        causa = registro_leitura.get("causa")
    if aceitar_sufixo_final and "subtipo_final" in registro_leitura:
        if "subtipo" in registro_leitura and registro_leitura["subtipo"] != registro_leitura["subtipo_final"]:
            raise ValueError(f"Subtipo divergente entre 'subtipo' e 'subtipo_final' em {origem} ({id_amostra})")
        subtipo = registro_leitura["subtipo_final"]
    else:
        subtipo = registro_leitura.get("subtipo")

    if causa not in CAUSAS_COM_INDISPONIVEL:
        raise ValueError(f"Causa fora da taxonomia fechada em {origem} ({id_amostra}): {causa!r}")

    if subtipo == "":
        subtipo = None
    if causa == m13.UNIDADE:
        if subtipo not in SUBTIPOS_UNIDADE:
            raise ValueError(f"Subtipo obrigatório e fechado para causa 'unidade' em {origem} ({id_amostra}): {subtipo!r}")
    elif subtipo is not None:
        raise ValueError(f"Subtipo deve ser vazio/None quando causa != 'unidade' em {origem} ({id_amostra})")
    return causa, subtipo


def _sigmoide(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


def _metrica_proporcao(k: int, n: int) -> dict:
    return {
        "k": k,
        "n": n,
        "proporcao": (k / n) if n else None,
        "ic_wilson_95": intervalo_wilson(k, n),
        "limite_superior_exato_95": limite_superior_binomial_exato(k, n),
    }


def _estimador_estratificado(
    estratos: tuple[str, ...],
    populacao_por_estrato: Mapping[str, int],
    pares_kn: Mapping[str, tuple[int, int]],
    sens_min_kn: Mapping[str, tuple[int, int]],
    sens_max_kn: Mapping[str, tuple[int, int]],
) -> dict:
    n_total = sum(populacao_por_estrato[e] for e in estratos)
    if n_total == 0:
        return {
            "estratos": estratos,
            "populacao_total": 0,
            "valido": False,
            "estimativa": None,
            "variancia": None,
            "ep": None,
            "ic_95": None,
            "metodo_ic": None,
            "n_ef": None,
            "pesos": {e: None for e in estratos},
            "sensibilidade": {"minimo": None, "maximo": None},
        }

    ativos = [e for e in estratos if populacao_por_estrato[e] > 0]
    pesos = {e: (populacao_por_estrato[e] / n_total) for e in estratos}

    def _media_ponderada(tabela_kn: Mapping[str, tuple[int, int]]) -> float | None:
        if any(tabela_kn[e][1] == 0 for e in ativos):
            return None
        if all(tabela_kn[e][0] == 0 for e in ativos):
            return 0.0
        if all(tabela_kn[e][0] == tabela_kn[e][1] for e in ativos):
            return 1.0
        return sum(pesos[e] * (tabela_kn[e][0] / tabela_kn[e][1]) for e in ativos)

    sens_min = _media_ponderada(sens_min_kn)
    sens_max = _media_ponderada(sens_max_kn)
    theta = _media_ponderada(pares_kn)
    if theta is None:
        return {
            "estratos": estratos,
            "populacao_total": n_total,
            "valido": False,
            "estimativa": None,
            "variancia": None,
            "ep": None,
            "ic_95": None,
            "metodo_ic": "estrato_sem_conclusivos",
            "n_ef": None,
            "pesos": pesos,
            "sensibilidade": {"minimo": sens_min, "maximo": sens_max},
        }

    variancia = 0.0
    sem_variancia = False
    denom_nef = 0.0
    for e in ativos:
        k_h, n_h = pares_kn[e]
        n_pop_h = populacao_por_estrato[e]
        w_h = pesos[e]
        f_h = n_h / n_pop_h
        denom_nef += (w_h * w_h) * max(0.0, 1.0 - f_h) / n_h
        if n_h == n_pop_h:
            continue
        if n_h < 2:
            sem_variancia = True
            continue
        p_h = k_h / n_h
        variancia += (w_h * w_h) * (1.0 - f_h) * (p_h * (1.0 - p_h)) / (n_h - 1)

    if sem_variancia and theta not in (0.0, 1.0):
        return {
            "estratos": estratos,
            "populacao_total": n_total,
            "valido": True,
            "estimativa": theta,
            "variancia": None,
            "ep": None,
            "ic_95": None,
            "metodo_ic": "indisponivel_n_menor_que_2",
            "n_ef": (1.0 / denom_nef) if denom_nef > 0 else None,
            "pesos": pesos,
            "sensibilidade": {"minimo": sens_min, "maximo": sens_max},
        }

    ep = 0.0 if sem_variancia else math.sqrt(max(0.0, variancia))
    n_ef = (1.0 / denom_nef) if denom_nef > 0.0 else None

    if theta in (0.0, 1.0):
        if n_ef is not None:
            ic_95 = _wilson_continuo(theta, n_ef, z=Z_95)
            metodo_ic = "wilson_n_ef"
        else:
            ic_95 = (theta, theta)
            metodo_ic = "censo_completo"
    elif ep == 0.0:
        ic_95 = (theta, theta)
        metodo_ic = "ponto_degenerado"
    else:
        logit_t = math.log(theta / (1.0 - theta))
        delta = Z_95 * ep / (theta * (1.0 - theta))
        ic_95 = (_sigmoide(logit_t - delta), _sigmoide(logit_t + delta))
        metodo_ic = "logito"

    return {
        "estratos": estratos,
        "populacao_total": n_total,
        "valido": True,
        "estimativa": theta,
        "variancia": None if sem_variancia else variancia,
        "ep": None if sem_variancia else ep,
        "ic_95": ic_95,
        "metodo_ic": metodo_ic,
        "n_ef": n_ef,
        "pesos": pesos,
        "sensibilidade": {"minimo": sens_min, "maximo": sens_max},
    }


def _satisfaz_manter(
    peca_m: Mapping,
    lote_m: Mapping,
    controle_m: Mapping,
    criterio_controle: str,
) -> bool:
    for m in (peca_m, lote_m):
        if m["n"] == 0 or m["proporcao"] is None or m["ic_wilson_95"] is None:
            return False
        if m["proporcao"] > TETO_INDEVIDO_MANTER or m["ic_wilson_95"][1] >= TETO_WILSON_SUP_MANTER:
            return False
    if controle_m["n"] == 0:
        return False
    if criterio_controle == "exato":
        limite_ctrl = controle_m["limite_superior_exato_95"]
    else:
        limite_ctrl = controle_m["ic_wilson_95"][1] if controle_m["ic_wilson_95"] is not None else None
    return limite_ctrl is not None and limite_ctrl <= TETO_CONTROLE_MANTER


def apurar_validacao(
    leituras_a: Mapping[str, Mapping],
    leituras_b: Mapping[str, Mapping],
    adjudicacoes: Mapping[str, Mapping] | None,
    gabarito: Mapping[str, Mapping],
    populacao_por_estrato: Mapping[str, int],
    *,
    criterio_controle: str = "exato",
) -> dict:
    """Apura concordância pré-adjudicação, métricas por estrato, estimadores estratificados e portões.

    Retorna somente agregados estatísticos (sem identificadores individuais, textos livres,
    justificativas, fornecedores ou documentos).
    """
    if criterio_controle not in ("exato", "wilson"):
        raise ValueError("criterio_controle deve ser 'exato' ou 'wilson'")

    if set(populacao_por_estrato.keys()) != set(ESTRATOS):
        raise ValueError(f"populacao_por_estrato deve conter exatamente {ESTRATOS}")
    pop = {e: _validar_inteiro_nao_negativo(populacao_por_estrato[e], f"populacao_por_estrato[{e}]") for e in ESTRATOS}

    ids_gabarito = set(gabarito.keys())
    if set(leituras_a.keys()) != ids_gabarito:
        raise ValueError("leituras_a não tem cobertura exata dos id_amostra do gabarito")
    if set(leituras_b.keys()) != ids_gabarito:
        raise ValueError("leituras_b não tem cobertura exata dos id_amostra do gabarito")
    adjudicacoes_mapa = adjudicacoes or {}
    if not set(adjudicacoes_mapa.keys()) <= ids_gabarito:
        raise ValueError("adjudicacoes contém id_amostra ausente do gabarito")

    contagem_por_estrato: Counter[str] = Counter()
    pares_disponiveis: list[tuple[str, str | None, str, str | None]] = []
    finais_por_estrato: dict[str, list[dict]] = {e: [] for e in ESTRATOS}
    pre_inc_por_estrato: dict[str, Counter[str]] = {e: Counter() for e in ESTRATOS}
    total_divergencias = 0
    total_indisponiveis_pre = 0

    for id_amostra in sorted(ids_gabarito):
        gab = gabarito[id_amostra]
        estrato = gab.get("estrato")
        if estrato not in ESTRATOS:
            raise ValueError(f"Estrato inválido no gabarito para {id_amostra}: {estrato!r}")
        contagem_por_estrato[estrato] += 1

        ca, sa = _extrair_leitura(leituras_a[id_amostra], "leituras_a", id_amostra)
        cb, sb = _extrair_leitura(leituras_b[id_amostra], "leituras_b", id_amostra)

        if (ca, sa) != (cb, sb):
            total_divergencias += 1
            if id_amostra not in adjudicacoes_mapa:
                raise ValueError(f"Divergência sem adjudicação para {id_amostra}")
            cf, sf = _extrair_leitura(
                adjudicacoes_mapa[id_amostra], "adjudicacoes", id_amostra, aceitar_sufixo_final=True
            )
        elif id_amostra in adjudicacoes_mapa:
            cf, sf = _extrair_leitura(
                adjudicacoes_mapa[id_amostra], "adjudicacoes", id_amostra, aceitar_sufixo_final=True
            )
        else:
            cf, sf = ca, sa

        if ca == INDISPONIVEL or cb == INDISPONIVEL:
            total_indisponiveis_pre += 1
        else:
            pares_disponiveis.append((ca, sa, cb, sb))
            pre_inc_por_estrato[estrato]["disponiveis_pre"] += 1
            if ca == m13.NAO_DEU:
                pre_inc_por_estrato[estrato]["leitor_a"] += 1
            if cb == m13.NAO_DEU:
                pre_inc_por_estrato[estrato]["leitor_b"] += 1
            if ca == m13.NAO_DEU or cb == m13.NAO_DEU:
                pre_inc_por_estrato[estrato]["ao_menos_um"] += 1

        finais_por_estrato[estrato].append({
            "causa": cf,
            "subtipo": sf,
            "acima_da_mediana": bool(gab.get("acima_da_mediana")),
            "quantidade_maior_que_1": bool(gab.get("quantidade_maior_que_1")),
        })

    for e in ESTRATOS:
        if contagem_por_estrato[e] > pop[e]:
            raise ValueError(f"Amostra do estrato '{e}' ({contagem_por_estrato[e]}) excede a população ({pop[e]})")

    # Concordância pré-adjudicação.
    def _binario(causa: str) -> str:
        return "unidade" if causa == m13.UNIDADE else "nao_unidade"

    def _tres_classes(causa: str) -> str:
        if causa == m13.UNIDADE:
            return "unidade"
        if causa == m13.NAO_DEU:
            return m13.NAO_DEU
        return "outra_causa"

    binario_principal = kappa_de_cohen(
        [(_binario(ca), _binario(cb)) for ca, _, cb, _ in pares_disponiveis],
        ("unidade", "nao_unidade"),
    )
    pares_conclusivos = [
        (_binario(ca), _binario(cb))
        for ca, _, cb, _ in pares_disponiveis
        if ca != m13.NAO_DEU and cb != m13.NAO_DEU
    ]
    binario_conclusivos = {
        **kappa_de_cohen(pares_conclusivos, ("unidade", "nao_unidade")),
        "pares_removidos_inconclusivos": len(pares_disponiveis) - len(pares_conclusivos),
    }
    tres_por_tres = kappa_de_cohen(
        [(_tres_classes(ca), _tres_classes(cb)) for ca, _, cb, _ in pares_disponiveis],
        ("unidade", "outra_causa", m13.NAO_DEU),
    )
    seis_por_seis = kappa_de_cohen(
        [(ca, cb) for ca, _, cb, _ in pares_disponiveis],
        CAUSAS,
    )
    pares_subtipos = [(sa, sb) for ca, sa, cb, sb in pares_disponiveis if ca == m13.UNIDADE and cb == m13.UNIDADE]
    subtipos_bruto = kappa_de_cohen(pares_subtipos, SUBTIPOS_UNIDADE)
    kappa_subtipos_aplicavel = subtipos_bruto["n"] >= MINIMO_PARES_KAPPA_SUBTIPOS and not subtipos_bruto["degenerado"]
    subtipos_unidade = {
        **subtipos_bruto,
        "kappa_aplicavel": kappa_subtipos_aplicavel,
        "kappa": subtipos_bruto["kappa"] if kappa_subtipos_aplicavel else None,
    }

    # Métricas por estrato (pós-adjudicação).
    por_estrato: dict[str, dict] = {}
    pares_indevido_kn: dict[str, tuple[int, int]] = {}
    sens_indevido_min_kn: dict[str, tuple[int, int]] = {}
    sens_indevido_max_kn: dict[str, tuple[int, int]] = {}

    pares_unidade_kn: dict[str, tuple[int, int]] = {}
    sens_unidade_min_kn: dict[str, tuple[int, int]] = {}
    sens_unidade_max_kn: dict[str, tuple[int, int]] = {}

    for e in ESTRATOS:
        registros_e = finais_por_estrato[e]
        sorteados = len(registros_e)
        indisponiveis = sum(1 for r in registros_e if r["causa"] == INDISPONIVEL)
        disponiveis_lista = [r for r in registros_e if r["causa"] != INDISPONIVEL]
        disponiveis = len(disponiveis_lista)
        inconclusivos = sum(1 for r in disponiveis_lista if r["causa"] == m13.NAO_DEU)
        conclusivos_lista = [r for r in disponiveis_lista if r["causa"] != m13.NAO_DEU]
        conclusivos = len(conclusivos_lista)
        taxa_inc = (inconclusivos / disponiveis) if disponiveis else None

        por_causa = {causa: sum(1 for r in disponiveis_lista if r["causa"] == causa) for causa in CAUSAS}
        por_subtipo = {
            sub: sum(1 for r in conclusivos_lista if r["causa"] == m13.UNIDADE and r["subtipo"] == sub)
            for sub in SUBTIPOS_UNIDADE
        }
        k_unidade = por_causa[m13.UNIDADE]
        k_indevido = conclusivos - k_unidade

        # Indicadora comum de prevalência de erro de unidade nos 4 estratos.
        pares_unidade_kn[e] = (k_unidade, conclusivos)
        sens_unidade_min_kn[e] = (k_unidade, disponiveis)
        sens_unidade_max_kn[e] = (k_unidade + inconclusivos, disponiveis)

        if e in (ESTRATO_PECA, ESTRATO_LOTE):
            metrica_alvo = "aviso_indevido"
            principal = _metrica_proporcao(k_indevido, conclusivos)
            melhor_caso = _metrica_proporcao(k_indevido, disponiveis)
            pior_caso = _metrica_proporcao(k_indevido + inconclusivos, disponiveis)
            pares_indevido_kn[e] = (k_indevido, conclusivos)
            sens_indevido_min_kn[e] = (k_indevido, disponiveis)
            sens_indevido_max_kn[e] = (k_indevido + inconclusivos, disponiveis)
        else:
            metrica_alvo = "erro_de_unidade"
            principal = _metrica_proporcao(k_unidade, conclusivos)
            melhor_caso = _metrica_proporcao(k_unidade, disponiveis)
            pior_caso = _metrica_proporcao(k_unidade + inconclusivos, disponiveis)

        disp_pre = pre_inc_por_estrato[e]["disponiveis_pre"]
        bloco = {
            "populacao": pop[e],
            "sorteados": sorteados,
            "disponiveis": disponiveis,
            "indisponiveis": indisponiveis,
            "conclusivos": conclusivos,
            "inconclusivos": inconclusivos,
            "taxa_inconclusivos": taxa_inc,
            "inconclusivos_pre_adjudicacao": {
                "disponiveis_pre": disp_pre,
                "leitor_a": pre_inc_por_estrato[e]["leitor_a"],
                "leitor_b": pre_inc_por_estrato[e]["leitor_b"],
                "ao_menos_um": pre_inc_por_estrato[e]["ao_menos_um"],
                "taxa_ao_menos_um": (pre_inc_por_estrato[e]["ao_menos_um"] / disp_pre) if disp_pre else None,
            },
            "metrica": metrica_alvo,
            "k": principal["k"],
            "proporcao": principal["proporcao"],
            "ic_wilson_95": principal["ic_wilson_95"],
            "limite_superior_exato_95": principal["limite_superior_exato_95"],
            "taxa_unidade_confirmada": (k_unidade / conclusivos) if conclusivos else None,
            "sensibilidade": {
                "melhor_caso": melhor_caso,
                "pior_caso": pior_caso,
            },
            "por_causa": por_causa,
            "por_subtipo_unidade": por_subtipo,
        }

        if e == ESTRATO_ATIPICO_SEM_AVISO:
            def _quebra(filtro) -> dict:
                sub_disp = [r for r in disponiveis_lista if filtro(r)]
                sub_conc = [r for r in conclusivos_lista if filtro(r)]
                sub_inc = sum(1 for r in sub_disp if r["causa"] == m13.NAO_DEU)
                sub_uni = sum(1 for r in sub_conc if r["causa"] == m13.UNIDADE)
                return {
                    "disponiveis": len(sub_disp),
                    "conclusivos": len(sub_conc),
                    "inconclusivos": sub_inc,
                    "unidade": sub_uni,
                    "proporcao_no_subgrupo": (sub_uni / len(sub_conc)) if sub_conc else None,
                    "proporcao_sobre_conclusivos_estrato": (sub_uni / conclusivos) if conclusivos else None,
                    "sensibilidade_sobre_disponiveis_estrato": {
                        "melhor_caso": (sub_uni / disponiveis) if disponiveis else None,
                        "pior_caso": ((sub_uni + sub_inc) / disponiveis) if disponiveis else None,
                    },
                }

            bloco["quebras"] = {
                "acima_da_mediana": _quebra(lambda r: r["acima_da_mediana"]),
                "abaixo_da_mediana": _quebra(lambda r: not r["acima_da_mediana"]),
                "acima_da_mediana_com_qtd_maior_1": _quebra(
                    lambda r: r["acima_da_mediana"] and r["quantidade_maior_que_1"]
                ),
            }

        por_estrato[e] = bloco

    # Estimadores estratificados ponderados.
    aviso_indevido_marcados = _estimador_estratificado(
        (ESTRATO_PECA, ESTRATO_LOTE),
        pop,
        pares_indevido_kn,
        sens_indevido_min_kn,
        sens_indevido_max_kn,
    )
    prevalencia_unidade_carga = _estimador_estratificado(
        ESTRATOS,
        pop,
        pares_unidade_kn,
        sens_unidade_min_kn,
        sens_unidade_max_kn,
    )

    # Portões de decisão (Seção 7 do protocolo).
    kappa_principal = binario_principal["kappa"]
    kappa_insuficiente = kappa_principal is None or kappa_principal < MINIMO_KAPPA_BINARIO
    estratos_inconclusivos_altos = [
        e for e in ESTRATOS
        if por_estrato[e]["taxa_inconclusivos"] is not None
        and por_estrato[e]["taxa_inconclusivos"] > TETO_INCONCLUSIVOS_POR_ESTRATO
    ]
    pausar_metodo = bool(kappa_insuficiente or estratos_inconclusivos_altos)

    def _dispara_recalibrar(metrica: Mapping) -> bool:
        if metrica["n"] == 0 or metrica["proporcao"] is None or metrica["ic_wilson_95"] is None:
            return False
        return (
            metrica["proporcao"] > LIMIAR_RECALIBRAR_PONTO
            or metrica["ic_wilson_95"][0] > LIMIAR_RECALIBRAR_INF
        )

    peca_m = {
        "n": por_estrato[ESTRATO_PECA]["conclusivos"],
        "proporcao": por_estrato[ESTRATO_PECA]["proporcao"],
        "ic_wilson_95": por_estrato[ESTRATO_PECA]["ic_wilson_95"],
        "limite_superior_exato_95": por_estrato[ESTRATO_PECA]["limite_superior_exato_95"],
    }
    lote_m = {
        "n": por_estrato[ESTRATO_LOTE]["conclusivos"],
        "proporcao": por_estrato[ESTRATO_LOTE]["proporcao"],
        "ic_wilson_95": por_estrato[ESTRATO_LOTE]["ic_wilson_95"],
        "limite_superior_exato_95": por_estrato[ESTRATO_LOTE]["limite_superior_exato_95"],
    }
    ctrl_m = {
        "n": por_estrato[ESTRATO_CONTROLE]["conclusivos"],
        "proporcao": por_estrato[ESTRATO_CONTROLE]["proporcao"],
        "ic_wilson_95": por_estrato[ESTRATO_CONTROLE]["ic_wilson_95"],
        "limite_superior_exato_95": por_estrato[ESTRATO_CONTROLE]["limite_superior_exato_95"],
    }

    recalibrar = _dispara_recalibrar(peca_m) or _dispara_recalibrar(lote_m)
    recalibrar_pior_caso = (
        _dispara_recalibrar(por_estrato[ESTRATO_PECA]["sensibilidade"]["pior_caso"])
        or _dispara_recalibrar(por_estrato[ESTRATO_LOTE]["sensibilidade"]["pior_caso"])
    )

    quebra_qtd = por_estrato[ESTRATO_ATIPICO_SEM_AVISO]["quebras"]["acima_da_mediana_com_qtd_maior_1"]
    prop_qtd = quebra_qtd["proporcao_sobre_conclusivos_estrato"]
    estudar_qtd_maior_1_acima_mediana = bool(prop_qtd is not None and prop_qtd > LIMIAR_QTD_MAIOR_1_ACIMA_MEDIANA)
    prop_qtd_pior = quebra_qtd["sensibilidade_sobre_disponiveis_estrato"]["pior_caso"]
    estudar_qtd_pior_caso = bool(prop_qtd_pior is not None and prop_qtd_pior > LIMIAR_QTD_MAIOR_1_ACIMA_MEDIANA)

    manter_principal = (not pausar_metodo) and _satisfaz_manter(peca_m, lote_m, ctrl_m, criterio_controle)
    manter_pior_caso = (not pausar_metodo) and _satisfaz_manter(
        por_estrato[ESTRATO_PECA]["sensibilidade"]["pior_caso"],
        por_estrato[ESTRATO_LOTE]["sensibilidade"]["pior_caso"],
        por_estrato[ESTRATO_CONTROLE]["sensibilidade"]["pior_caso"],
        criterio_controle,
    )
    sensivel_a_inconclusivos = bool(manter_principal and not manter_pior_caso)
    manter_regra = bool(manter_principal and not sensivel_a_inconclusivos)

    return {
        "totais": {
            "sorteados": len(ids_gabarito),
            "divergencias_adjudicadas": total_divergencias,
            "indisponiveis_pre_adjudicacao": total_indisponiveis_pre,
            "pares_avaliados_concordancia": len(pares_disponiveis),
            "populacao_total": sum(pop.values()),
        },
        "concordancia": {
            "binario_principal": binario_principal,
            "binario_conclusivos": binario_conclusivos,
            "tres_por_tres": tres_por_tres,
            "seis_por_seis": seis_por_seis,
            "subtipos_unidade": subtipos_unidade,
        },
        "por_estrato": por_estrato,
        "estimadores_estratificados": {
            "aviso_indevido_marcados": aviso_indevido_marcados,
            "prevalencia_unidade_carga": prevalencia_unidade_carga,
        },
        "portoes_de_decisao": {
            "criterio_controle": criterio_controle,
            "manter_regra": manter_regra,
            "manter_regra_estimador_principal": manter_principal,
            "manter_regra_pior_caso": manter_pior_caso,
            "sensivel_a_inconclusivos": sensivel_a_inconclusivos,
            "recalibrar": recalibrar,
            "recalibrar_pior_caso": recalibrar_pior_caso,
            "estudar_qtd_maior_1_acima_mediana": estudar_qtd_maior_1_acima_mediana,
            "estudar_qtd_maior_1_acima_mediana_pior_caso": estudar_qtd_pior_caso,
            "pausar_metodo": pausar_metodo,
            "motivos_pausa": {
                "kappa_abaixo_do_minimo": kappa_insuficiente,
                "estratos_acima_do_teto_de_inconclusivos": estratos_inconclusivos_altos,
            },
        },
    }
