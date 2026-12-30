"""Cobertura observada nas páginas da medição 8, sem identificar municípios, compradores ou fornecedores."""
from __future__ import annotations

import re
from collections import Counter, defaultdict

from investigacao.documento import cnpj_valido


def controle(valor) -> str | None:
    """Número de controle de contratação, inclusive para órgãos com CNPJ alfanumérico."""
    chave = str(valor or "").strip()
    if not chave.isascii():
        return None
    chave = chave.upper()
    if re.fullmatch(r"[0-9A-Z]{12}[0-9]{2}-1-[0-9]{6}/[0-9]{4}", chave) and cnpj_valido(chave[:14]):
        return chave
    return None


def municipio(linha: dict) -> str | None:
    codigo = str((linha.get("unidadeOrgao") or {}).get("codigoIbge") or "").strip()
    # Confere só o formato. Não há confronto com a malha territorial nesta medição.
    if re.fullmatch(r"(?:1[1-7]|2[1-9]|3[1-3]|35|4[1-3]|5[0-3])[0-9]{5}", codigo):
        return codigo
    return None


def _positivo(valor) -> bool:
    return bool(re.fullmatch(r"0*[1-9][0-9]*", str(valor).strip()))


def _itens(pares: list[tuple[dict, list[dict]]], chaves: set[str]) -> dict:
    """Primeira página. Um item repetido com campos divergentes não entra na interseção."""
    itens = defaultdict(set)
    sem_numero = 0
    for compra, lista in pares:
        chave = controle(compra.get("numeroControlePNCP"))
        if chave not in chaves:
            continue
        for item in lista:
            numero = str(item.get("numeroItem")).strip()
            if not _positivo(numero):
                sem_numero += 1
                continue
            unidade = item.get("unidadeMedida")
            unidade = " ".join(unidade.upper().split()) if isinstance(unidade, str) else ""
            codigo = str(item.get("catalogoCodigoItem")).strip()
            itens[chave, numero.lstrip("0")].add((item.get("materialOuServico") == "M", codigo, unidade,
                                      item.get("temResultado") is True))
    unicos = [next(iter(v)) for v in itens.values() if len(v) == 1]
    materiais = [(c, u, r) for material, c, u, r in unicos if material]
    return {
        "linhas_sem_numero": sem_numero,
        "itens_conflitantes": len(itens) - len(unicos),
        "itens_distintos_sem_conflito": len(unicos),
        "materiais": len(materiais),
        "materiais_com_unidade_preenchida": sum(bool(u) for _, u, _ in materiais),
        "materiais_com_codigo_unidade_e_resultado": sum(_positivo(c) and bool(u) and r for c, u, r in materiais),
    }


def dia_completo(dia: dict, modalidades: range) -> bool:
    """Se todas as modalidades responderam e as contratações recebidas são as que a fonte declarou."""
    declaradas = dia["por_modalidade_do_compras_gov"]
    return (set(declaradas) == set(modalidades) and all(type(n) is int and n >= 0 for n in declaradas.values())
            and declaradas == dia.get("linhas_recebidas_por_modalidade") and dia.get("contratacoes") == sum(declaradas.values()))


def medir(amostra: list[dict], pares: list[tuple[dict, list[dict]]], compras: dict, totais: dict,
          origem_compras: str, modalidades: range) -> dict:
    """Compara apenas as contratações da amostra. A referência é o conjunto de dias da medição."""
    base = {controle(chave) for chave in compras}
    completa = (bool(totais) and all(dia_completo(dia, modalidades) for dia in totais.values())
                and all(linha["dia"] in totais for linha in amostra)
                and None not in base and len(base) == sum(dia["contratacoes"] for dia in totais.values()))
    por_chave = defaultdict(set)
    descartados = set()
    sem_chave = 0
    for linha in amostra:
        municipal = (linha.get("orgaoEntidade") or {}).get("esferaId") == "M"
        chave = controle(linha.get("numeroControlePNCP"))
        if not chave:
            if municipal:
                sem_chave += 1
                descartados.add((linha["dia"], municipio(linha)))
            continue
        origem = str(linha.get("usuarioNome") or "").strip().casefold()
        # Uma chave encontrada prevalece mesmo que duas páginas indiquem sistemas diferentes.
        por_chave[chave].add((municipal, linha["dia"], municipio(linha), None if chave in base else origem))

    # Dia, município ou sistema diferentes para uma mesma chave tornam a atribuição incerta.
    grupos = {}
    conflitos = 0
    for chave, valores in por_chave.items():
        if len(valores) > 1:
            conflitos += int(any(municipal for municipal, *_ in valores))
            descartados.update((dia, codigo) for municipal, dia, codigo, _ in valores if municipal)
            continue
        municipal, dia, codigo, origem = next(iter(valores))
        if not municipal:
            continue
        if chave in base:
            grupo = "encontradas_no_compras_gov"
        elif not completa or origem in ("", "não informado", origem_compras.casefold()):
            grupo = "inconclusivas"
        else:
            grupo = "outros_sistemas_sem_correspondencia"
        grupos[chave] = (dia, codigo, grupo)

    def resumo(dia=None):
        recorte = {k: v for k, v in grupos.items() if dia is None or v[0] == dia}
        contagem = Counter(g for _, _, g in recorte.values())
        dentro = {c for _, c, g in recorte.values() if c and g == "encontradas_no_compras_gov"}
        fora = {c for _, c, g in recorte.values() if c and g == "outros_sistemas_sem_correspondencia"}
        incertos = {c for _, c, g in recorte.values() if c and g == "inconclusivas"}
        incertos.update(c for d, c in descartados if dia is None or d == dia)
        return {
            "contratacoes": len(recorte),
            "sem_codigo_municipal_valido": sum(c is None for _, c, _ in recorte.values()),
            "encontradas_no_compras_gov": contagem["encontradas_no_compras_gov"],
            "inconclusivas": contagem["inconclusivas"],
            "outros_sistemas_sem_correspondencia": contagem["outros_sistemas_sem_correspondencia"] if completa else None,
            "codigos_comuns": len(dentro & fora) if completa else None,
            "codigos_so_nos_outros_sistemas": len(fora - dentro - incertos) if completa else None,
        }

    return {
        "comparacao_completa": completa,
        "linhas_municipais_sem_chave_valida": sem_chave,
        "chaves_com_conflito": conflitos,
        "dias": {dia: resumo(dia) for dia in sorted(totais)},
        "periodo": resumo(),
        "itens_por_grupo": {grupo: _itens(pares, {k for k, (_, _, g) in grupos.items() if g == grupo})
                            for grupo in sorted({g for _, _, g in grupos.values()})},
    }
