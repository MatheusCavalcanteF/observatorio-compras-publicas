"""Mascaramento de fornecedor pessoa física e de CNPJ cujo nome costuma ser o de uma pessoa.

Regra do projeto: pessoa física não aparece com nome nem CPF. Ela é agregada como
"pessoa física (n)". MEI recebe o mesmo cuidado, porque a razão social costuma ser o
nome da pessoa, às vezes acompanhado do CPF. Na dúvida, o fornecedor é mascarado.

A ordem da decisão:

1. documento com 11 dígitos, documento mascarado ou tipo de pessoa "PF": pessoa física. Tipo de
   pessoa "PE" ou a palavra ESTRANGEIRO no lugar do documento: fornecedor estrangeiro. Documento
   ausente, com nome: pessoa física. Qualquer outro documento que não é CNPJ válido, numérico ou
   alfanumérico, com o dígito verificador conferido (`documento.py`): identificador não reconhecido.
   As duas últimas classes saem sem nome (decisões de 28/11 e 23/12/2026);
2. com o cruzamento com a base do CNPJ da Receita (`Cadastro`), decidido em 27/11/2026:
   - CNPJ básico que aparece mais de uma vez no arquivo de empresas (decisão de 28/11/2026): sem
     confirmação de pessoa jurídica, porque não dá para saber qual linha vale;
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
   - razão social que começa com um CNPJ ou com os 8 primeiros dígitos dele ("12.345.678 NOME
     SOBRENOME"), ou que traz um CPF em qualquer posição, com qualquer separador: mascarado como
     empresário individual;
   - razão social com marca de sociedade ou entidade (LTDA, EIRELI, S.A., cooperativa, associação
     e outras da lista abaixo): exibida;
   - qualquer outra: mascarada como "sem confirmação de pessoa jurídica".

Qualquer sinal de uma pessoa só mascara (decisão de 28/11/2026). O cadastro é o de hoje, e o
nome exibido vem do registro da compra, que pode ser de quando a empresa era empresário
individual. Por isso, nos passos 2 e 3, o registro da compra também decide: natureza informada
2135 ou de uma pessoa só, ou razão social no formato de firma individual (a regra do passo 4),
mascaram o fornecedor mesmo quando o cadastro o exibiria (`sinal_de_uma_pessoa`). Natureza
informada de limitada, não informada ou fora da tabela não é sinal de uma pessoa só: aí vale o
cadastro.

Pela decisão de 25/11/2026, nenhum nome vai para o site antes do cruzamento (passo 2). Os
passos 3 e 4 servem às medições e à prova de conceito local. A medição 7 compara o passo 4
com a natureza jurídica informada.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, time

from investigacao.documento import cnpj_valido, normalizar_documento, tem_formato_de_cpf
from investigacao.texto import sem_acentos

PESSOA_FISICA = "pessoa física"
MEI = "empresário individual"
UMA_PESSOA = "CNPJ de uma pessoa"
SEM_CONFIRMACAO = "sem confirmação de pessoa jurídica"
ESTRANGEIRO = "fornecedor estrangeiro"
NAO_RECONHECIDO = "identificador não reconhecido"
NAO_IDENTIFICADO = "não identificado"
PESSOA_JURIDICA = "pessoa jurídica"
MASCARADOS = (PESSOA_FISICA, MEI, UMA_PESSOA, SEM_CONFIRMACAO, ESTRANGEIRO, NAO_RECONHECIDO, NAO_IDENTIFICADO)
# Texto que a pesquisa de preços põe no lugar do documento de fornecedor estrangeiro (medição 16).
MARCADOR_DE_ESTRANGEIRO = "ESTRANGEIRO"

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

# Hífen, travessões e sinal de menos, que a fonte usa um pelo outro.
_TRACO = r"\-\u2010-\u2015\u2212"
# CPF em texto livre: 11 dígitos soltos, 9 + 2 ou 3 + 3 + 3 + 2, com espaço opcional em volta do separador. Vírgula não separa
# (R$ 123.456.789,09), nem ponto em 9 + 2 (123456789.12 é um valor). A barra só vale antes dos 2 últimos, porque 220/380/440 60 HZ é
# a tensão de um motor. Única regra do projeto para a guarda dos arquivos prontos e para a ficha de validação.
FORMA_DE_CPF = re.compile(
    rf"(?<!\d)(?:\d{{11}}|\d{{9}}\s*[/{_TRACO}]\s*\d{{2}}"
    rf"|\d{{3}}(?:(?:\s*[.{_TRACO}]\s*|\s+)\d{{3}}){{2}}(?:\s*[./{_TRACO}]\s*|\s+)\d{{2}})(?!\d)")
# Na razão social não há tensão nem soma, então cada separador pode ser qualquer um, ou faltar. O CNPJ não casa em nenhuma das duas:
# os 4 dígitos da ordem nunca caem num grupo de 3 seguido de 2.
_SEPARADOR = rf"\s*(?:[./{_TRACO}]\s*)?"
CPF_NO_NOME = re.compile(rf"(?<!\d)\d{{3}}{_SEPARADOR}\d{{3}}{_SEPARADOR}\d{{3}}{_SEPARADOR}\d{{2}}(?!\d)")

_COMECA_COM_RAIZ_CNPJ = re.compile(r"^\s*\d{2}\.?\d{3}\.?\d{3}\s+\D")
# CNPJ antes do nome: os 14 dígitos com qualquer separador, ou a raiz com os dois pontos, com ou sem o resto. Com letras, a raiz
# precisa dos pontos e de um algarismo: sem eles, "MASTER10 COMERCIO" também teria a forma dela.
_COMECA_COM_CNPJ = re.compile(
    rf"\s*(?:\d{{2}}{_SEPARADOR}\d{{3}}{_SEPARADOR}\d{{3}}{_SEPARADOR}\d{{4}}{_SEPARADOR}\d{{2}}(?!\d)|\d{{2}}\.\d{{3}}\.\d{{3}}(?!\d)"
    rf"|(?=[A-Z.]*[0-9])[0-9A-Z]{{2}}\.[0-9A-Z]{{3}}\.[0-9A-Z]{{3}}(?:/?[0-9A-Z]{{4}}[{_TRACO}]?[0-9]{{2}})?(?![0-9A-Z]))(?=\W*[^\W\d])",
    re.IGNORECASE)
# Com letras e sem todos os pontos, quem decide é `cnpj_em_texto`.
_COMECA_COM_14_POSICOES = re.compile(
    rf"\s*([0-9A-Z]{{2}}\.?[0-9A-Z]{{3}}\.?[0-9A-Z]{{3}}/?[0-9A-Z]{{4}}[{_TRACO}]?[0-9]{{2}})(?![0-9A-Z])(?=\W*[^\W\d])", re.IGNORECASE)
# "ME" e "EPP" ficam de fora de propósito: são porte, e aparecem na firma de empresário individual.
_MARCA_DE_SOCIEDADE = re.compile(
    r"(^|[^A-Z])(LTDA|LIMITADA|EIRELI|SLU|S/A|S\.A\.?|SA|S/S|SOCIEDADE|COOPERATIVA|ASSOCIACAO|FUNDACAO|INSTITUTO|"
    r"COMPANHIA|CIA|SINDICATO|CONSORCIO|BANCO|UNIVERSIDADE|MUNICIPIO|PREFEITURA)($|[^A-Z])")


@dataclass(frozen=True)
class Cadastro:
    """O que o cruzamento com a base do CNPJ diz sobre um CNPJ básico. Não guarda nome nem documento.

    `natureza` é o código de 4 dígitos, ou None quando o CNPJ não está na base. `mei` é a opção
    pelo MEI. `socios` é (número de sócios, tipo do sócio), como sai de `cadastro_cnpj.contar_socios`,
    já sem administradores; None quando o CNPJ não tem quadro de sócios. `repetido` diz que o CNPJ
    básico aparece em mais de uma linha do arquivo de empresas.
    """
    natureza: str | None
    mei: bool = False
    socios: tuple[int, str] | None = None
    repetido: bool = False


FORA_DA_BASE = Cadastro(natureza=None)


_NATUREZA_COM_HIFEN = re.compile(r"[0-9]{3}-[0-9]")


def normalizar_natureza(valor) -> str | None:
    """Código de natureza jurídica em texto, ou None quando ausente. Única regra do projeto para isso.

    Inteiro não negativo vira texto de 4 dígitos: 0 vira "0000", 2062 vira "2062". None, texto
    vazio e texto só de espaços são natureza ausente. Texto perde os espaços das pontas, e o
    formato com dígito separado perde o hífen ("206-2" vira "2062"). Qualquer outro valor fica como
    veio, sem tirar sinal, ponto ou letra, e cai fora da tabela: -2054, 205.4, "20.62", True.
    """
    if valor is None:
        return None
    if isinstance(valor, int) and not isinstance(valor, bool) and valor >= 0:
        return f"{valor:04d}"
    texto = str(valor).strip()
    if not texto:
        return None
    if _NATUREZA_COM_HIFEN.fullmatch(texto):
        return texto.replace("-", "")
    return texto


def classe_pelo_cadastro(cadastro: Cadastro) -> str:
    """Classe de um CNPJ pelo cruzamento: PESSOA_JURIDICA ou uma das classes mascaradas."""
    natureza = normalizar_natureza(cadastro.natureza)
    if cadastro.repetido is not False:
        return SEM_CONFIRMACAO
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

    Ausente, pela regra de `normalizar_natureza`, não entra: é contada à parte. As medições contam
    esses casos, para a lista de naturezas mascaradas não crescer sem ninguém ver (decisão de
    27/11/2026).
    """
    codigo = normalizar_natureza(natureza)
    return codigo is not None and codigo not in NATUREZAS_CONHECIDAS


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


def cnpj_em_texto(trecho: str) -> bool:
    """Um trecho de texto com a forma de CNPJ é mesmo um: o verificador fecha e há algarismo antes dele.

    Sem isso, "SUPERMERCADO20" seria um CNPJ com letras.
    """
    documento = re.sub(f"[{_TRACO}]", "", normalizar_documento(trecho))
    return cnpj_valido(documento) and any(caractere.isdigit() for caractere in documento[:12])


def _fim_do_cnpj_no_comeco(nome: str) -> int:
    """Onde acaba o CNPJ, ou a raiz dele, que vem antes do nome; 0 se não há um."""
    if achado := _COMECA_COM_CNPJ.match(nome):
        return achado.end()
    achado = _COMECA_COM_14_POSICOES.match(nome)
    return achado.end() if achado and cnpj_em_texto(achado[1]) else 0


def nome_sem_documento(nome: str) -> str:
    """A razão social sem o CPF, onde quer que ele esteja, e sem o CNPJ do começo. O que vinha em volta deles fica."""
    return " ".join(CPF_NO_NOME.sub(" ", nome[_fim_do_cnpj_no_comeco(nome):]).split())


def sinal_de_uma_pessoa(natureza_juridica=None, nome=None) -> str | None:
    """Classe mascarada que o próprio registro da compra indica, sem olhar o cadastro; None se nenhuma.

    Natureza informada 2135 dá empresário individual; natureza informada de uma pessoa só
    (NATUREZAS_DE_UMA_PESSOA), CNPJ de uma pessoa; razão social que começa com um CNPJ ou com a raiz
    dele, ou que traz um CPF em qualquer posição, empresário individual. Natureza de limitada, não
    informada ou fora da tabela não é sinal de uma pessoa só.
    """
    natureza = normalizar_natureza(natureza_juridica)
    if natureza == NATUREZA_EMPRESARIO_INDIVIDUAL:
        return MEI
    if natureza in NATUREZAS_DE_UMA_PESSOA:
        return UMA_PESSOA
    nome = str(nome or "").strip()
    if _COMECA_COM_RAIZ_CNPJ.search(nome) or _fim_do_cnpj_no_comeco(nome) or CPF_NO_NOME.search(nome):
        return MEI
    return None


def classificar_fornecedor(documento=None, nome=None, tipo_pessoa=None, natureza_juridica=None,
                           cadastro: Cadastro | None = None) -> str:
    """Devolve PESSOA_JURIDICA ou uma das classes mascaradas (MASCARADOS).

    `cadastro` é o resultado do cruzamento com a base do CNPJ (FORA_DA_BASE quando o CNPJ não
    foi achado). Sem ele, vale a natureza jurídica informada pela fonte e, sem ela, a razão social.
    Com cadastro ou com natureza informada, um sinal de uma pessoa só no registro da compra
    (`sinal_de_uma_pessoa`) mascara o fornecedor que seria exibido.
    """
    normalizado = normalizar_documento(documento)
    nome = str(nome or "").strip()
    tipo = str(tipo_pessoa or "").strip().upper()
    natureza = normalizar_natureza(natureza_juridica)
    if tipo == "PF":
        return PESSOA_FISICA
    if tipo == "PE":
        return ESTRANGEIRO
    if "*" in normalizado or tem_formato_de_cpf(normalizado):
        return PESSOA_FISICA
    if not normalizado.strip() and not nome:
        return NAO_IDENTIFICADO
    if normalizado == MARCADOR_DE_ESTRANGEIRO:
        return ESTRANGEIRO
    if not normalizado.strip():
        # Documento ausente, com nome: não dá para afirmar que é empresa.
        return PESSOA_FISICA
    if not cnpj_valido(normalizado):
        # Caractere estranho, outro tamanho ou dígito verificador errado: não dá para afirmar que é
        # empresa nem que é pessoa (decisão de 28/11/2026).
        return NAO_RECONHECIDO
    sinal = sinal_de_uma_pessoa(natureza, nome)
    if cadastro is not None:
        classe = classe_pelo_cadastro(cadastro)
    elif natureza is not None:
        # A fonte não informa o quadro de sócios: sociedade limitada fica mascarada.
        classe = classe_pelo_cadastro(Cadastro(natureza=natureza))
    elif sinal is not None:
        return sinal
    elif _MARCA_DE_SOCIEDADE.search(sem_acentos(nome).upper()):
        return PESSOA_JURIDICA
    else:
        return SEM_CONFIRMACAO
    # Qualquer sinal de uma pessoa só mascara, mesmo que o cadastro ou a natureza exibam.
    return sinal if classe == PESSOA_JURIDICA and sinal is not None else classe


def fornecedor_publico(documento=None, nome=None, tipo_pessoa=None, natureza_juridica=None,
                       cadastro: Cadastro | None = None) -> dict:
    """O que pode ser exibido sobre um fornecedor. As classes mascaradas saem sem nome e sem documento."""
    classe = classificar_fornecedor(documento, nome, tipo_pessoa, natureza_juridica, cadastro)
    if classe == PESSOA_JURIDICA:
        return {"classe": classe, "documento": normalizar_documento(documento), "nome": str(nome or "").strip()}
    return {"classe": classe, "documento": None, "nome": None}


RESSALVA_SEM_NOME_NO_CADASTRO = "razão social da compra mais recente: o cadastro do CNPJ não traz a razão social"
_DATA_HORA_ISO = re.compile(r"([0-9]{4}-[0-9]{2}-[0-9]{2})(?:[T ]([0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]+)?)?")


def _data_comparavel(valor) -> str:
    """Data ISO válida (AAAA-MM-DD, preservando HH:MM:SS quando válido); qualquer outra coisa vira vazio."""
    texto = str(valor or "").strip()
    casou = _DATA_HORA_ISO.fullmatch(texto)
    if not casou:
        return ""
    data_texto, hora_texto = casou.groups()
    try:
        date.fromisoformat(data_texto)
        if hora_texto is not None:
            time.fromisoformat(hora_texto)
    except ValueError:
        return ""
    return f"{data_texto}T{hora_texto}" if hora_texto is not None else data_texto


def nome_para_exibir(nomes_da_compra, nome_no_cadastro=None) -> tuple[str | None, str | None]:
    """Nome de um fornecedor que a regra já exibe, e a ressalva, quando há (decisão de 28/11/2026).

    `nomes_da_compra` traz (data da compra, razão social) de cada registro. Com uma razão social
    só, vale ela. Com mais de uma, vale a do cadastro do CNPJ; se o cadastro não trouxer, vale a da
    compra mais recente, com a ressalva RESSALVA_SEM_NOME_NO_CADASTRO. Devolve (None, None) quando
    alguma variante tem o sinal de uma pessoa só, inclusive a razão social do cadastro, mesmo com
    uma razão social só na compra: aí o fornecedor fica mascarado. Data ausente, inválida ou fora
    do formato ISO (AAAA-MM-DD, com ou sem horário HH:MM:SS) conta como a mais antiga; no empate de
    data e horário, vale a última em ordem alfabética, para a escolha não depender da ordem dos
    registros.
    """
    pares = [(_data_comparavel(data), str(nome or "").strip()) for data, nome in nomes_da_compra]
    nomes = {nome for _, nome in pares if nome}
    if not nomes:
        return None, None
    cadastro = str(nome_no_cadastro or "").strip()
    if len(nomes) == 1:
        escolhido, ressalva = next(iter(nomes)), None
    elif cadastro:
        escolhido, ressalva = cadastro, None
    else:
        escolhido, ressalva = max((data, nome) for data, nome in pares if nome)[1], RESSALVA_SEM_NOME_NO_CADASTRO
    variantes = nomes | ({cadastro} if cadastro else set())
    if any(sinal_de_uma_pessoa(nome=nome) is not None for nome in variantes):
        return None, None
    return escolhido, ressalva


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
