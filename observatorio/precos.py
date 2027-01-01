"""Contrato de dados da pesquisa de preços: chave, tipos, unidade e as duas marcas de conferência.

A chave de um registro é `idItemCompra`. `idCompraItem` identifica o item da compra e se repete
quando o item tem mais de um fornecedor, então não serve de chave. O número da compra são os 17
primeiros dígitos de `idCompraItem`, como texto: o campo `idCompra` da fonte vem como número e
perde o zero à esquerda (medição 13). Os cinco últimos são o número do item. Quando ele passa de
99.999 e não cabe, a fonte escreve `0000*` no lugar (seis registros de laticínios, em 31/12/2026).

Registro fora do contrato interrompe o tratamento com `ContratoInvalido`, e critério de julgamento
fora da lista conhecida, com `CriterioDesconhecido`. As mensagens trazem a chave do registro e o
nome do campo, nunca o conteúdo.

Embalagem ambígua (`embalagem_ambigua`) é a que não diz quanto cabe nela: vem com uma medida e sem a capacidade ("EMB KG") ou com
a capacidade e sem a medida ("CX 50"). O preço dela fica fora de todas as estatísticas, e o registro continua na página, nos
arquivos e nos totais. A sigla sozinha ("UN", "KG") não é ambígua, e "SEM UNIDADE" tem o próprio tratamento em `orgaos.py` e
`perfil_fornecedor.py`.

Três marcas avisam que um preço talvez não se compare com os outros do grupo (mesmo código e mesma
unidade). Nenhuma exclui o preço das estatísticas nem da tabela:

- `valor_atipico`: o logaritmo do preço passa de MULTIPLO vezes a distância entre os quartis do
  grupo. É descrição estatística;
- `unidade_a_conferir`: o preço parece ser de uma peça da embalagem, porque multiplicado pela
  capacidade cai perto da mediana, ou de um lote inteiro lançado com quantidade 1;
- `outro_patamar`: os preços do grupo formam dois blocos distantes (`patamares`), e este está no que
  tem menos preços. É o que as outras duas não veem: com muitas caixas lançadas como unidade, os
  quartis se afastam, e a caixa deixa de ser atípica. Sai nas páginas e no CSV, não no Parquet.

As três valem True ou False quando a regra se aplica e None quando não se aplica: critério que não
é preço unitário, preço ausente ou zero, embalagem ambígua, ou grupo com menos de MINIMO_PARA_REGRA preços.
"""
from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timezone

from investigacao import estatistica
from investigacao.estatistica import MINIMO_PARA_REGRA
from investigacao.m05_precos import FATOR_LARGO, PRECO_UNITARIO, classe_do_criterio, unidade_de
from investigacao.m11_volume_e_tamanho import chave_do_registro
from observatorio.referencias import UFS

# Esquema da primeira versão (docs/plano.md), na ordem em que vai para o Parquet.
COLUNAS = ("registro", "item", "compra", "codigo", "pdm", "classe", "data", "preco", "quantidade", "unidade", "uf",
           "municipio", "uasg", "orgao", "esfera", "poder", "marca", "criterio", "unidade_a_conferir", "valor_atipico",
           "fornecedor_classe", "fornecedor_documento", "fornecedor_nome")

MULTIPLO = FATOR_LARGO  # 3: decisão de 25/11/2026, não resultado medido

# Limites da verificação de unidade. São decisões, escolhidas olhando os registros da investigação; a
# medição 17 mostra quantos preços cada parte marca e o que acontece com outros limites.
TOLERANCIA_DA_EMBALAGEM = 1.5  # preço vezes capacidade entre a mediana dividida e multiplicada por isto
PRECO_MAXIMO_DA_PECA = 0.5     # e o preço, sozinho, no máximo esta fração da mediana
VEZES_DO_LOTE = 10.0           # quantidade 1 e preço de pelo menos tantas vezes a mediana
PECA = "preço de peça da embalagem"
LOTE = "preço de lote com quantidade 1"

# Limites do aviso sobre o grupo inteiro (`dispersao`). Também são decisões, tomadas olhando os grupos publicados em 31/12/2026.
MINIMO_PARA_QUARTIS = 5     # com menos preços que isto, só a mediana
FAIXA_MAXIMA = 5            # terceiro quartil dividido pelo primeiro; e a distância mínima entre as medianas dos dois patamares
MINIMO_NO_PATAMAR = 5       # preços
PARCELA_DO_PATAMAR = 0.1    # dos preços do grupo, no mínimo
PARCELA_NO_VAO = 0.1        # dos preços do grupo, no máximo, no terço do meio entre as duas medianas
DOIS_PATAMARES, FAIXA_LARGA = "dois patamares", "faixa larga"
SEM_PRECO = "preço ausente ou zero"
SEM_CAPACIDADE = "embalagem sem a capacidade informada"
SEM_MEDIDA = "capacidade da embalagem sem a unidade de medida"
SEM_UNIDADE = unidade_de({})

_DATA_HORA = re.compile(
    r"(\d{4}-\d{2}-\d{2}[T ](?:[01]\d|2[0-3]):[0-5]\d(?::\d{2}(?:[.,](\d{1,9}))?)?)"
    r"(Z|[+-](?:[01]\d|2[0-3])(?::?[0-5]\d)?)?", re.ASCII)
# EX é o exterior: a fonte traz compras de órgãos federais fora do país.
_LUGARES = frozenset({*UFS, "EX"})
_ITEM = re.compile(r"[0-9]{22}")
_ITEM_ESTOURADO = re.compile(r"([0-9]{17})0000\*")
MAIOR_ITEM = 99_999  # o que cabe nas cinco posições
_PDM = re.compile(r"[0-9]{1,10}")


class ContratoInvalido(ValueError):
    """Registro da fonte fora do formato que o tratamento conhece."""


def _recusar(registro: dict, campo: str, motivo: str):
    raise ContratoInvalido(f"Registro {registro.get('idItemCompra')!r}: {campo} {motivo}")


def _inteiro(registro: dict, campo: str, obrigatorio: bool = True) -> int | None:
    valor = registro.get(campo)
    if valor is None and not obrigatorio:
        return None
    if not isinstance(valor, int) or isinstance(valor, bool) or valor < 0:
        _recusar(registro, campo, "não é um inteiro sem sinal")
    return valor


def _numero(registro: dict, campo: str) -> float | None:
    valor = registro.get(campo)
    if valor is None:
        return None
    if not isinstance(valor, (int, float)) or isinstance(valor, bool) or not math.isfinite(valor):
        _recusar(registro, campo, "não é um número finito")
    if valor < 0:
        _recusar(registro, campo, "não pode ser negativo")
    return float(valor)


def _texto(registro: dict, campo: str) -> str | None:
    valor = registro.get(campo)
    if valor is None:
        return None
    if not isinstance(valor, str):
        _recusar(registro, campo, "não é texto")
    return " ".join(valor.split()) or None


def _data(registro: dict) -> str | None:
    """O dia da compra é o da fonte, mesmo se o horário vier com fuso."""
    valor = _texto(registro, "dataCompra")
    if valor is None:
        return None
    try:
        # fromisoformat aceita outros desenhos ISO (20260115, 2026-W03-4); só AAAA-MM-DD serve.
        if date.fromisoformat(valor[:10]).isoformat() != valor[:10] or valor[10:11] not in ("", "T"):
            raise ValueError
        if len(valor) > 10:
            if not _DATA_HORA.fullmatch(valor):
                raise ValueError
            datetime.fromisoformat(valor.replace("Z", "+00:00"))
    except ValueError:
        _recusar(registro, "dataCompra", "não é uma data AAAA-MM-DD com horário opcional válido")
    return valor[:10]


def _item(registro: dict) -> str:
    """O identificador do item, como a fonte o escreve. Com asterisco no fim, só se os outros campos confirmam o estouro: o
    número do item não cabe em cinco posições, e `idCompra` é a mesma compra."""
    item = registro.get("idCompraItem")
    if isinstance(item, str):
        if _ITEM.fullmatch(item):
            return item
        estourado, numero, compra = _ITEM_ESTOURADO.fullmatch(item), registro.get("numeroItemCompra"), registro.get("idCompra")
        if estourado and type(numero) is int and numero > MAIOR_ITEM and type(compra) is int and compra == int(estourado[1]):
            return item
    _recusar(registro, "idCompraItem", "não tem 22 dígitos")


def normalizar(registro: dict) -> dict:
    """A linha do esquema para um registro da fonte, ainda sem as marcas e sem o fornecedor.

    Além das colunas, traz os nomes que as páginas mostram (órgão, município, descrição do código,
    PDM e classe) e a capacidade da embalagem. As colunas de fornecedor não existem até
    `fornecedores.aplicar`, para que nenhum arquivo saia sem passar pelo mascaramento.
    """
    try:
        chave = chave_do_registro(registro)
    except ValueError as erro:
        raise ContratoInvalido(str(erro)) from None
    capacidade = _numero(registro, "capacidadeUnidadeFornecimento")  # antes de `unidade_de`, que conta com um número
    item = _item(registro)
    pdm = str(registro.get("codigoPdm") if registro.get("codigoPdm") is not None else "").strip()
    if not _PDM.fullmatch(pdm):
        _recusar(registro, "codigoPdm", "não é um código numérico")
    uf = _texto(registro, "estado")
    if uf is not None and uf not in _LUGARES:
        _recusar(registro, "estado", "não é uma UF nem EX, de exterior")
    return {
        "registro": chave, "item": item, "compra": item[:17],
        "codigo": _inteiro(registro, "codigoItemCatalogo"), "pdm": pdm, "classe": _inteiro(registro, "codigoClasse"),
        "data": _data(registro), "preco": _numero(registro, "precoUnitario"),
        "quantidade": _numero(registro, "quantidade"), "unidade": unidade_de(registro), "uf": uf,
        "municipio": _inteiro(registro, "codigoMunicipio", obrigatorio=False), "uasg": _texto(registro, "codigoUasg"),
        "orgao": _inteiro(registro, "codigoOrgao", obrigatorio=False), "esfera": _texto(registro, "esfera"),
        "poder": _texto(registro, "poder"), "marca": _texto(registro, "marca"), "criterio": classe_do_criterio(registro),
        "nome_da_unidade_compradora": _texto(registro, "nomeUasg"), "nome_do_municipio": _texto(registro, "municipio"),
        "descricao": _texto(registro, "descricaoItem"), "nome_do_pdm": _texto(registro, "nomePdm"),
        "nome_da_classe": _texto(registro, "nomeClasse"),
        "capacidade": capacidade,
    }


# ---------- chave única ----------

_CAMPO_ATUALIZACAO = "dataHoraAtualizacaoItem"
Instante = tuple[datetime, int]


def _instante(registro: dict) -> Instante | None:
    """Instante em UTC, ou hora local sem fuso. Preserva também frações menores que um microssegundo."""
    texto = registro.get(_CAMPO_ATUALIZACAO)
    if texto is None:
        return None
    partes = _DATA_HORA.fullmatch(texto) if isinstance(texto, str) else None
    if partes:
        try:
            hora = datetime.fromisoformat(texto.replace("Z", "+00:00"))
            if hora.tzinfo is not None:
                hora = hora.astimezone(timezone.utc)
            return hora, int((partes[2] or "").ljust(9, "0")[6:])
        except (ValueError, OverflowError):
            pass
    _recusar(registro, _CAMPO_ATUALIZACAO, "não é uma data e hora válida")


def juntar(lotes) -> dict:
    """Por chave, conserva a versão mais recente e conta cada outra versão uma vez.

    Horários sem fuso só se comparam com outros sem fuso. Um conflito no mesmo instante,
    mesmo numa versão antiga, interrompe a junção em qualquer ordem dos lotes.
    """
    registros: dict[int, dict] = {}
    # Só as chaves com mais de uma versão precisam de histórico para detectar conflitos fora de ordem.
    versoes: dict[int, dict[Instante, dict]] = {}
    linhas = repetidas = substituidas = 0
    for lote in lotes:
        for registro in lote:
            try:
                chave = chave_do_registro(registro)
            except ValueError as erro:
                raise ContratoInvalido(str(erro)) from None
            instante = _instante(registro)
            linhas += 1
            anterior = registros.get(chave)
            if anterior is None:
                registros[chave] = registro
                continue
            if anterior == registro:
                repetidas += 1
                continue
            ultimo = _instante(anterior)
            if instante is None or ultimo is None or (instante[0].tzinfo is None) != (ultimo[0].tzinfo is None):
                raise ContratoInvalido(f"Registro {chave}: dois conteúdos para a mesma chave, sem horários comparáveis")
            historico = versoes.setdefault(chave, {ultimo: anterior})
            mesmo = historico.get(instante)
            if mesmo is not None:
                if mesmo | {_CAMPO_ATUALIZACAO: registro[_CAMPO_ATUALIZACAO]} != registro:
                    raise ContratoInvalido(f"Registro {chave}: dois conteúdos para a mesma chave no mesmo instante")
                repetidas += 1
                # Só a grafia varia. Mantenha uma das originais, sempre a mesma.
                if registro[_CAMPO_ATUALIZACAO] >= mesmo[_CAMPO_ATUALIZACAO]:
                    continue
            else:
                substituidas += 1
            historico[instante] = registro
            if instante >= ultimo:
                registros[chave] = registro
    return {"registros": registros, "linhas": linhas, "repetidas": repetidas, "substituidas": substituidas}


# ---------- marcas ----------

def embalagem_ambigua(linha: dict) -> str | None:
    """SEM_CAPACIDADE, SEM_MEDIDA ou None. É a única regra que diz isso; quem precisa dela chama esta função.

    Lê o nome da unidade, porque a versão publicada não guarda a medida à parte. Vale porque as siglas da fonte não têm espaço:
    a unidade completa tem dois ("EMB 5 KG"), e a sigla sozinha, nenhum.
    """
    if linha["unidade"] == SEM_UNIDADE:
        return None
    espacos, capacidade = linha["unidade"].count(" "), linha["capacidade"] or 0
    if espacos and not capacidade:
        return SEM_CAPACIDADE
    return SEM_MEDIDA if capacidade > 1 and espacos < 2 else None


def motivo_de_fora(linha: dict) -> str | None:
    """Por que o preço não entra nas estatísticas: o critério, se não é preço unitário, a falta do preço ou a embalagem ambígua."""
    if linha["criterio"] != PRECO_UNITARIO:
        return linha["criterio"]
    return embalagem_ambigua(linha) if estatistica.preco_valido(linha["preco"]) else SEM_PRECO


def comparavel(linha: dict) -> bool:
    """O preço entra nas estatísticas: critério de preço unitário, preço acima de zero e embalagem sem ambiguidade."""
    return motivo_de_fora(linha) is None


def fora_das_estatisticas(linhas: list[dict]) -> dict[str, int]:
    """Quantos registros não entram nas estatísticas, por motivo. Cada registro conta em um só."""
    return dict(sorted(Counter(motivo for linha in linhas if (motivo := motivo_de_fora(linha))).items()))


def por_grupo(linhas: list[dict]) -> dict[tuple[int, str], list[dict]]:
    """Linhas por (código, unidade), o grupo em que preços se comparam."""
    grupos = defaultdict(list)
    for linha in linhas:
        grupos[(linha["codigo"], linha["unidade"])].append(linha)
    return dict(grupos)


def nomes_por_codigo(linhas: list[dict], codigo: str, nome: str) -> dict:
    """O primeiro nome preenchido de cada código, ou None. A fonte pode trazer o nome num registro e deixar vazio em outro."""
    nomes = {}
    for linha in linhas:
        nomes[linha[codigo]] = nomes.get(linha[codigo]) or linha[nome]
    return nomes


def motivo_da_unidade(preco: float, quantidade: float | None, capacidade: float | None, mediana: float,
                      tolerancia: float = TOLERANCIA_DA_EMBALAGEM, maximo_da_peca: float = PRECO_MAXIMO_DA_PECA,
                      vezes_do_lote: float = VEZES_DO_LOTE) -> str | None:
    """PECA, LOTE ou None, pela decisão de 26/11/2026 (unidade a conferir).

    Peça: a unidade é uma embalagem de várias peças ou medidas, o preço fica bem abaixo da mediana e,
    multiplicado pela capacidade, cai perto dela. Lote: quantidade 1 com preço de muitas vezes a mediana.
    """
    if capacidade and capacidade > 1 and preco <= mediana * maximo_da_peca \
            and mediana / tolerancia <= preco * capacidade <= mediana * tolerancia:
        return PECA
    if quantidade == 1 and preco >= mediana * vezes_do_lote:
        return LOTE
    return None


def _corte(ordenados: list[float], logaritmos: list[float]) -> int | None:
    """Onde começa o segundo bloco: o ponto que mais afasta as médias dos dois, em logaritmo, entre os que deixam preços bastantes de
    cada lado. Sem esse mínimo, um preço digitado errado ficaria sozinho num bloco e esconderia os outros dois."""
    quantos, total, soma = len(ordenados), math.fsum(logaritmos), 0.0
    melhor, corte = 0.0, None
    for i in range(1, quantos):
        soma += logaritmos[i - 1]
        menor = min(i, quantos - i)
        if menor < MINIMO_NO_PATAMAR or menor / quantos < PARCELA_DO_PATAMAR or ordenados[i] == ordenados[i - 1]:
            continue
        afastamento = ((total - soma) / (quantos - i) - soma / i) ** 2 * i * (quantos - i)
        if afastamento > melhor:
            melhor, corte = afastamento, i
    return corte


def patamares(valores: list[float]) -> dict | None:
    """Os dois blocos de preço do grupo, ou None se ele não se divide assim.

    Divide-se quando cada bloco tem MINIMO_NO_PATAMAR preços e PARCELA_DO_PATAMAR do grupo, a mediana de cima é pelo menos FAIXA_MAXIMA
    vezes a de baixo e quase não há preço no meio do caminho. `corte` é o menor preço do patamar de cima. A conta não diz a causa: pode
    ser a caixa lançada como unidade ou um código que reúne produtos diferentes.
    """
    if len(valores) < MINIMO_PARA_REGRA:
        return None
    ordenados = sorted(valores)
    logaritmos = [math.log(valor) for valor in ordenados]
    corte = _corte(ordenados, logaritmos)
    if corte is None:
        return None
    baixo, alto = (estatistica.quantil(bloco, 0.5) for bloco in (ordenados[:corte], ordenados[corte:]))
    razao = estatistica.razao_finita(alto, baixo)  # None: tão distantes que a razão não cabe num float
    if razao is not None and razao < FAIXA_MAXIMA:
        return None
    inicio, terco = math.log(baixo), (math.log(alto) - math.log(baixo)) / 3
    no_vao = sum(inicio + terco < logaritmo < inicio + 2 * terco for logaritmo in logaritmos)
    if no_vao / len(ordenados) > PARCELA_NO_VAO:
        return None
    return {"corte": ordenados[corte], "baixo": {"precos": corte, "mediana": arredondar_preco(baixo)},
            "alto": {"precos": len(ordenados) - corte, "mediana": arredondar_preco(alto)}}


def dispersao(valores: list[float]) -> dict:
    """O aviso sobre o grupo inteiro, quando a mediana junta preços que não são da mesma coisa: DOIS_PATAMARES, com os dois, ou
    FAIXA_LARGA, se o terceiro quartil passa de FAIXA_MAXIMA vezes o primeiro. Vazio nos outros casos."""
    if dois := patamares(valores):
        return {"aviso": DOIS_PATAMARES, "patamares": dois}
    if len(valores) < MINIMO_PARA_QUARTIS:
        return {}
    resumo = estatistica.resumo(valores)
    return {"aviso": FAIXA_LARGA} if resumo["q3"] > FAIXA_MAXIMA * resumo["q1"] else {}


def _no_outro_patamar(preco: float, dois: dict | None) -> bool:
    """O preço está no patamar com menos preços. Com o mesmo número nos dois, no de cima."""
    if dois is None:
        return False
    return (preco < dois["corte"]) is (dois["baixo"]["precos"] < dois["alto"]["precos"])


def marcar(linhas: list[dict]) -> None:
    """Preenche `valor_atipico`, `unidade_a_conferir`, `motivo_da_unidade` e `outro_patamar` em cada linha, por grupo."""
    for grupo in por_grupo(linhas).values():
        precos = [linha["preco"] for linha in grupo if comparavel(linha)]
        limites = estatistica.limites_de_valor_atipico(precos, MULTIPLO)
        mediana = estatistica.resumo(precos)["mediana"] if len(precos) >= MINIMO_PARA_REGRA else None
        dois = patamares(precos)
        for linha in grupo:
            linha["motivo_da_unidade"] = None
            if limites is None or not comparavel(linha):
                linha["valor_atipico"] = linha["unidade_a_conferir"] = linha["outro_patamar"] = None
                continue
            linha["valor_atipico"] = estatistica.e_valor_atipico(linha["preco"], limites)
            linha["motivo_da_unidade"] = motivo_da_unidade(linha["preco"], linha["quantidade"], linha["capacidade"], mediana)
            linha["unidade_a_conferir"] = linha["motivo_da_unidade"] is not None
            linha["outro_patamar"] = _no_outro_patamar(linha["preco"], dois)


def arredondar_preco(valor: float) -> float:
    """Seis casas. O valor positivo que elas zerariam fica com sete algarismos: zero não é o preço."""
    return round(valor, 6) or float(f"{valor:.6e}")


def ordem(linha: dict) -> tuple:
    """A posição da linha em todos os arquivos. O registro desempata, então a ordem é uma só."""
    return linha["codigo"], linha["data"] or "", linha["item"], linha["registro"]


def tratar(registros: dict[int, dict]) -> list[dict]:
    """Todas as linhas do esquema, marcadas e em ordem estável. O fornecedor entra depois."""
    linhas = [normalizar(registro) for registro in registros.values()]
    linhas.sort(key=ordem)
    marcar(linhas)
    return linhas
