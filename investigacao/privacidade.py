"""Mascaramento de fornecedor pessoa física e de CNPJ cujo nome costuma ser o de uma pessoa.

Regra do projeto: pessoa física não aparece com nome nem CPF. Ela é agregada como
"pessoa física (n)". MEI recebe o mesmo cuidado, porque a razão social costuma ser o
nome da pessoa, às vezes acompanhado do CPF. Na dúvida, o fornecedor é mascarado.

A ordem da decisão:

1. documento com 11 dígitos, documento mascarado ou tipo de pessoa "PF": pessoa física;
2. com o cruzamento com a base do CNPJ da Receita (`Cadastro`), decidido em 27/11/2026:
   - opção pelo MEI ou natureza 2135 (empresário individual): mascarado como empresário individual;
   - naturezas de uma pessoa só (2305, 2313, 2321, 4014, 4090 e 4120): mascarado como CNPJ de uma pessoa;
   - sociedade limitada (2062 ou 2240) com um sócio só que não é pessoa jurídica: CNPJ de uma pessoa;
   - sociedade limitada sem quadro de sócios, sem nenhum sócio ou com quadro em forma inesperada,
     natureza não informada (0000 e 8885), natureza fora da tabela de 26/11/2026 ou CNPJ que não
     está na base: sem confirmação de pessoa jurídica;
   - as demais: exibidas;
3. sem o cruzamento, com natureza jurídica informada pela fonte: a mesma regra, sem quadro de
   sócios; sociedade limitada fica mascarada;
4. sem cruzamento e sem natureza jurídica (caso da pesquisa de preços):
   - razão social que começa com os 8 primeiros dígitos de um CNPJ ("12.345.678 NOME
     SOBRENOME") ou termina com 11 dígitos: mascarado como empresário individual;
   - razão social com marca de sociedade ou entidade (LTDA, EIRELI, S.A., cooperativa, associação
     e outras da lista abaixo): exibida;
   - qualquer outra: mascarada como "sem confirmação de pessoa jurídica".

Pela decisão de 25/11/2026, nenhum nome vai para o site antes do cruzamento (passo 2). Os
passos 3 e 4 servem às medições e à prova de conceito local. A medição 7 compara o passo 4
com a natureza jurídica informada.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from investigacao.texto import sem_acentos

PESSOA_FISICA = "pessoa física"
MEI = "empresário individual"
UMA_PESSOA = "CNPJ de uma pessoa"
SEM_CONFIRMACAO = "sem confirmação de pessoa jurídica"
NAO_IDENTIFICADO = "não identificado"
PESSOA_JURIDICA = "pessoa jurídica"
MASCARADOS = (PESSOA_FISICA, MEI, UMA_PESSOA, SEM_CONFIRMACAO, NAO_IDENTIFICADO)

# Tabela de naturezas jurídicas da Receita, lida em 26/11/2026 pela medição 14 (92 códigos).
# Código fora dela é mascarado até alguém conferir o que ele é.
NATUREZAS_CONHECIDAS = frozenset({
    "0000", "1015", "1023", "1031", "1040", "1058", "1066", "1074", "1082", "1104", "1112", "1120",
    "1139", "1147", "1155", "1163", "1171", "1180", "1198", "1210", "1228", "1236", "1244", "1252",
    "1260", "1279", "1287", "1295", "1309", "1317", "1325", "1333", "1341", "1350", "2011", "2038",
    "2046", "2054", "2062", "2070", "2089", "2097", "2100", "2127", "2135", "2143", "2151", "2160",
    "2178", "2194", "2216", "2224", "2232", "2240", "2259", "2267", "2275", "2283", "2291", "2305",
    "2313", "2321", "2330", "2348", "3034", "3069", "3077", "3085", "3107", "3115", "3131", "3204",
    "3212", "3220", "3239", "3247", "3255", "3263", "3271", "3280", "3298", "3301", "3310", "3328",
    "3999", "4014", "4090", "4120", "5010", "5029", "5037", "8885",
})
NATUREZA_EMPRESARIO_INDIVIDUAL = "2135"
# Empresa individual de responsabilidade limitada (empresária e simples), sociedade unipessoal de
# advocacia, empresa individual imobiliária, candidato a cargo eletivo e produtor rural pessoa física.
NATUREZAS_DE_UMA_PESSOA = frozenset({"2305", "2313", "2321", "4014", "4090", "4120"})
NATUREZAS_NAO_INFORMADAS = frozenset({"0000", "8885"})
# Sociedade empresária limitada e sociedade simples limitada. Desde 2019 a limitada pode ter um
# sócio só (sociedade limitada unipessoal), e não há código próprio para isso.
LIMITADAS = frozenset({"2062", "2240"})
# Tipo de sócio na base da Receita: 1 pessoa jurídica, 2 pessoa física, 3 estrangeiro, e "misto"
# quando o CNPJ tem sócios de mais de um tipo (cadastro_cnpj.contar_socios). Sócio único só deixa
# exibir quando é pessoa jurídica; o estrangeiro pode ser pessoa física e também mascara.
SOCIO_PESSOA_JURIDICA = "1"
TIPOS_DE_QUADRO = frozenset({"1", "2", "3", "misto"})

_COMECA_COM_RAIZ_CNPJ = re.compile(r"^\s*\d{2}\.?\d{3}\.?\d{3}\s+\D")
_TERMINA_COM_CPF = re.compile(r"(^|\D)\d{3}\.?\d{3}\.?\d{3}-?\d{2}\s*$")
# "ME" e "EPP" ficam de fora de propósito: são porte, e aparecem na firma de empresário individual.
_MARCA_DE_SOCIEDADE = re.compile(
    r"(^|[^A-Z])(LTDA|LIMITADA|EIRELI|SLU|S/A|S\.A\.?|SA|S/S|SOCIEDADE|COOPERATIVA|ASSOCIACAO|FUNDACAO|INSTITUTO|"
    r"COMPANHIA|CIA|SINDICATO|CONSORCIO|BANCO|UNIVERSIDADE|MUNICIPIO|PREFEITURA)($|[^A-Z])")


@dataclass(frozen=True)
class Cadastro:
    """O que o cruzamento com a base do CNPJ diz sobre um CNPJ básico. Não guarda nome nem documento.

    `natureza` é o código de 4 dígitos, ou None quando o CNPJ não está na base. `mei` é a opção
    pelo MEI. `socios` é (número de sócios, tipo do sócio), como sai de `cadastro_cnpj.contar_socios`,
    já sem administradores; None quando o CNPJ não tem quadro de sócios.
    """
    natureza: str | None
    mei: bool = False
    socios: tuple[int, str] | None = None


FORA_DA_BASE = Cadastro(natureza=None)


def so_digitos(valor) -> str:
    return re.sub(r"\D", "", str(valor or ""))


def classe_pelo_cadastro(cadastro: Cadastro) -> str:
    """Classe de um CNPJ pelo cruzamento: PESSOA_JURIDICA ou uma das classes mascaradas."""
    natureza = so_digitos(cadastro.natureza) if cadastro.natureza is not None else None
    if cadastro.mei or natureza == NATUREZA_EMPRESARIO_INDIVIDUAL:
        return MEI
    if natureza is None or natureza not in NATUREZAS_CONHECIDAS or natureza in NATUREZAS_NAO_INFORMADAS:
        return SEM_CONFIRMACAO
    if natureza in NATUREZAS_DE_UMA_PESSOA:
        return UMA_PESSOA
    if natureza in LIMITADAS:
        return _classe_da_limitada(cadastro.socios)
    return PESSOA_JURIDICA


def natureza_fora_da_tabela(natureza) -> bool:
    """Natureza informada que não está na tabela de 26/11/2026 e por isso mascara o fornecedor.

    Vazia não entra: é natureza não informada. As medições contam esses casos, para a lista de
    naturezas mascaradas não crescer sem ninguém ver (decisão de 27/11/2026).
    """
    texto = "" if natureza is None else str(natureza).strip()
    return bool(texto) and so_digitos(texto) not in NATUREZAS_CONHECIDAS


def _classe_da_limitada(socios) -> str:
    """Na dúvida, esconde: quadro ausente, vazio ou fora da forma (número, tipo) não exibe nome."""
    try:
        quantidade, tipo = socios
    except (TypeError, ValueError):
        return SEM_CONFIRMACAO
    if (not isinstance(quantidade, int) or isinstance(quantidade, bool) or quantidade < 1
            or not isinstance(tipo, str) or tipo not in TIPOS_DE_QUADRO):
        return SEM_CONFIRMACAO
    if quantidade == 1 and tipo != SOCIO_PESSOA_JURIDICA:
        return UMA_PESSOA
    return PESSOA_JURIDICA


def classificar_fornecedor(documento=None, nome=None, tipo_pessoa=None, natureza_juridica=None,
                           cadastro: Cadastro | None = None) -> str:
    """Devolve PESSOA_JURIDICA ou uma das classes mascaradas (MASCARADOS).

    `cadastro` é o resultado do cruzamento com a base do CNPJ (FORA_DA_BASE quando o CNPJ não
    foi achado). Sem ele, vale a natureza jurídica informada pela fonte e, sem ela, a razão social.
    """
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
    if cadastro is not None:
        return classe_pelo_cadastro(cadastro)
    if natureza:
        # A fonte não informa o quadro de sócios: sociedade limitada fica mascarada.
        return classe_pelo_cadastro(Cadastro(natureza=natureza))
    if _COMECA_COM_RAIZ_CNPJ.search(nome) or _TERMINA_COM_CPF.search(nome):
        return MEI
    if _MARCA_DE_SOCIEDADE.search(sem_acentos(nome).upper()):
        return PESSOA_JURIDICA
    return SEM_CONFIRMACAO


def fornecedor_publico(documento=None, nome=None, tipo_pessoa=None, natureza_juridica=None,
                       cadastro: Cadastro | None = None) -> dict:
    """O que pode ser exibido sobre um fornecedor. As classes mascaradas saem sem nome e sem documento."""
    classe = classificar_fornecedor(documento, nome, tipo_pessoa, natureza_juridica, cadastro)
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
