"""Mascaramento de fornecedor pessoa física e empresário individual (o que inclui o MEI).

Regra do projeto: pessoa física não aparece com nome nem CPF. Ela é agregada como
"pessoa física (n)". MEI recebe o mesmo cuidado, porque a razão social costuma ser o
nome da pessoa, às vezes acompanhado do CPF.

Nenhuma fonte de compras traz um campo "é MEI". O que existe, em parte das fontes, é a
natureza jurídica: o MEI é um empresário individual (código 213-5). A regra é:

1. documento com 11 dígitos, documento mascarado ou tipo de pessoa "PF": pessoa física;
2. natureza jurídica informada: empresário individual é mascarado; as demais são exibidas;
3. natureza jurídica ausente (caso da pesquisa de preços):
   - razão social que começa com os 8 primeiros dígitos de um CNPJ ("12.345.678 NOME
     SOBRENOME") ou termina com 11 dígitos: mascarado como empresário individual;
   - razão social com marca de sociedade ou entidade (LTDA, EIRELI, S.A., cooperativa, associação
     e outras da lista abaixo): exibida;
   - qualquer outra: mascarada como "sem confirmação de pessoa jurídica".

Na dúvida o fornecedor é mascarado. A medição 7 compara o passo 3 com a natureza jurídica
informada, para saber quantos empresários individuais ele deixaria passar.
"""
from __future__ import annotations

import re

from investigacao.texto import sem_acentos

PESSOA_FISICA = "pessoa física"
MEI = "empresário individual"
SEM_CONFIRMACAO = "sem confirmação de pessoa jurídica"
NAO_IDENTIFICADO = "não identificado"
PESSOA_JURIDICA = "pessoa jurídica"
MASCARADOS = (PESSOA_FISICA, MEI, SEM_CONFIRMACAO, NAO_IDENTIFICADO)

_COMECA_COM_RAIZ_CNPJ = re.compile(r"^\s*\d{2}\.?\d{3}\.?\d{3}\s+\D")
_TERMINA_COM_CPF = re.compile(r"(^|\D)\d{3}\.?\d{3}\.?\d{3}-?\d{2}\s*$")
_NATUREZA_INDIVIDUAL = {"2135", "213-5"}
# "ME" e "EPP" ficam de fora de propósito: são porte, e aparecem na firma de empresário individual.
_MARCA_DE_SOCIEDADE = re.compile(
    r"(^|[^A-Z])(LTDA|LIMITADA|EIRELI|SLU|S/A|S\.A\.?|SA|S/S|SOCIEDADE|COOPERATIVA|ASSOCIACAO|FUNDACAO|INSTITUTO|"
    r"COMPANHIA|CIA|SINDICATO|CONSORCIO|BANCO|UNIVERSIDADE|MUNICIPIO|PREFEITURA)($|[^A-Z])")


def so_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def classificar_fornecedor(documento=None, nome=None, tipo_pessoa=None, natureza_juridica=None) -> str:
    """Devolve PESSOA_JURIDICA ou uma das classes mascaradas (MASCARADOS)."""
    documento_texto = str(documento or "").strip()
    digitos = so_digitos(documento_texto)
    nome = str(nome or "").strip()
    tipo = str(tipo_pessoa or "").strip().upper()
    natureza = str(natureza_juridica or "").strip()
    if tipo == "PF" or "*" in documento_texto or len(digitos) == 11:
        return PESSOA_FISICA
    if not digitos and not nome:
        return NAO_IDENTIFICADO
    if len(digitos) != 14:
        # Documento ausente ou em formato que não é CNPJ: não dá para afirmar que é empresa.
        return PESSOA_FISICA
    if natureza:
        return MEI if natureza in _NATUREZA_INDIVIDUAL else PESSOA_JURIDICA
    if _COMECA_COM_RAIZ_CNPJ.search(nome) or _TERMINA_COM_CPF.search(nome):
        return MEI
    if _MARCA_DE_SOCIEDADE.search(sem_acentos(nome).upper()):
        return PESSOA_JURIDICA
    return SEM_CONFIRMACAO


def fornecedor_publico(documento=None, nome=None, tipo_pessoa=None, natureza_juridica=None) -> dict:
    """O que pode ser exibido sobre um fornecedor. As classes mascaradas saem sem nome e sem documento."""
    classe = classificar_fornecedor(documento, nome, tipo_pessoa, natureza_juridica)
    if classe == PESSOA_JURIDICA:
        return {"classe": classe, "documento": so_digitos(documento), "nome": str(nome or "").strip()}
    return {"classe": classe, "documento": None, "nome": None}


def agregar_fornecedores(fornecedores: list[dict]) -> list[dict]:
    """Conta compras por fornecedor exibível. Cada classe mascarada vira uma linha só, "rótulo (n)".

    O n é o número de registros, não de pessoas: contar pessoas exigiria guardar o identificador.
    """
    juridicas: dict[str, dict] = {}
    mascarados: dict[str, int] = {}
    for fornecedor in fornecedores:
        if fornecedor["classe"] == PESSOA_JURIDICA:
            linha = juridicas.setdefault(fornecedor["documento"], {"classe": PESSOA_JURIDICA,
                                                                   "documento": fornecedor["documento"],
                                                                   "nome": fornecedor["nome"], "registros": 0})
            linha["registros"] += 1
        else:
            mascarados[fornecedor["classe"]] = mascarados.get(fornecedor["classe"], 0) + 1
    linhas = sorted(juridicas.values(), key=lambda linha: (-linha["registros"], linha["documento"]))
    for classe in MASCARADOS:
        if classe in mascarados:
            linhas.append({"classe": classe, "documento": None,
                           "nome": f"{classe} ({mascarados[classe]})", "registros": mascarados[classe]})
    return linhas
