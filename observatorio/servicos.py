"""Preço de serviço no Compras.gov.br (catálogo CATSER): contrato do registro, unidades e quando dá para comparar. Sem rede.

Nenhuma página do site usa este módulo ainda. A medição 22 mostra os números por trás de cada regra.

O registro
----------
A consulta é outra (`3_consultarServico`), e o registro não é o do material: não tem classe, PDM, marca, unidade de fornecimento nem
capacidade. A única unidade é `nomeUnidadeMedida`, que pode vir vazia. A chave é a mesma, `idItemCompra`. O número da compra vem como texto,
mas sem o zero da frente; aqui ele volta a ter 17 dígitos e precisa começar pelo código da unidade compradora.

Privacidade
-----------
`normalizar` não devolve nada do fornecedor, nem o objeto da compra, nem a descrição escrita pelo órgão: serviço é prestado por pessoa física
com frequência, e esses textos às vezes trazem CPF. Quem for publicar fornecedor precisa passar pelo mascaramento de `fornecedores.py`. A
série gravada por `salvar` é material de trabalho e só pode ficar em `dados/` ou fora de qualquer repositório.

Quando um preço entra na comparação
-----------------------------------
`motivo_de_fora` diz por que um registro não entra:

- o critério não é preço unitário confirmado, com a mesma regra dos materiais, ou o preço é zero. Serviço traz um critério que os materiais
  não têm, técnica e preço, em que o menor preço não decide;
- não há unidade, ou ela não mede o serviço. "UNIDADE" serve tanto para uma visita quanto para o contrato inteiro; "MÊS" e "POSTO" dizem
  por quanto tempo ou por quantos lugares se paga, e não quanto serviço é. UNIDADES traz todas as do catálogo, uma a uma;
- a quantidade é 1 ou menos. Quase ninguém contrata um metro quadrado ou um quilo: com quantidade 1, o preço costuma ser o do contrato.

Com o que sobra, `avaliar` junta os preços do mesmo código e da mesma unidade e diz se o grupo é comparável. Ele precisa ter MINIMO_PARA_REGRA
preços, vir de MINIMO_DE_COMPRAS compras e não variar mais que três quartos dos grupos de materiais com os mesmos mínimos. A variação é a
razão entre o terceiro e o primeiro quartil, medida duas vezes: entre os preços e entre as compras, cada uma com a mediana dela, porque os
itens de uma compra só costumam repetir o mesmo preço e fariam o grupo parecer mais regular do que é.

Passar na regra não garante que os serviços sejam iguais. O código de serviço é largo: o de aluguel de veículo com motorista junta
veículo leve e pesado no próprio nome.

As mensagens de erro dizem a chave do registro e o campo, nunca o conteúdo.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

from investigacao.comum import em_pasta_versionada
from investigacao.estatistica import MINIMO_PARA_REGRA, resumo
from investigacao.m05_precos import MAIOR_DESCONTO, NAO_CONFIRMADO, PRECO_UNITARIO, CriterioDesconhecido, classe_do_criterio
from investigacao.texto import normalizar_unidade
from observatorio.referencias import UFS as UFS_DO_BRASIL, _sem_chave_repetida

FONTE = "Compras.gov.br, dados abertos, pesquisa de preços de serviços"

# Os campos do registro de `3_consultarServico`, conferidos na medição 22. Campo novo é ignorado; campo que falta para a leitura.
CAMPOS = frozenset("""
    idCompra idItemCompra forma modalidade criterioJulgamento numeroItemCompra descricaoItem codigoItemCatalogo nomeUnidadeMedida
    siglaUnidadeMedida quantidade precoUnitario percentualMaiorDesconto niFornecedor nomeFornecedor codigoUasg nomeUasg codigoMunicipio
    municipio estado codigoOrgao nomeOrgao poder esfera dataCompra dataHoraAtualizacaoCompra dataHoraAtualizacaoItem dataResultado
    dataHoraAtualizacaoUasg objetoCompra descricaoDetalhadaItem dataAtualizacaoFato
""".split())

# Todas as unidades que o catálogo de serviços aceita, na forma de `normalizar_unidade`. True é a que diz quanto serviço foi feito: área,
# volume, comprimento, massa, tempo de trabalho ou de uso, velocidade contratada, página impressa e ponto de função, que mede o tamanho de um
# programa. As outras contam alguma coisa sem dizer o tamanho dela, o período ou os dois. Uma unidade nova para a leitura: alguém decide.
UNIDADES = {
    **dict.fromkeys(("METRO QUADRADO", "METRO QUADRADO / MES", "METRO CUBICO", "LITRO", "METRO LINEAR", "QUILOMETRO", "KILOMETRO RODADO",
                     "KILOGRAMA", "TONELADA", "HORA", "HOMEM/HORA", "HORA SERVICO TECNICO", "MINUTOS", "DIA", "MEGA BITS/SEGUNDO", "PAGINA",
                     "COPIA", "LAUDAS", "PONTO DE FUNCAO"), True),
    **dict.fromkeys(("UNIDADE", "OUTRAS UNIDADES", "UND SERVICO TECNICO", "UND SERVICO EM NUVEM", "POSTO", "POSTO/DIA", "POSTO/MES",
                     "KM RODADO/POSTO", "P/CHAM + KM RODADO", "MES / MESES", "FIXO MENSAL", "VALOR FIXO MENSAL", "PAGINAS MES", "COPIA POR MES",
                     "PERC DESCONTO", "PERFIL PROFISSIONAL", "PF DE SUSTENTACAO", "SPRINT", "NIVEL MIN SERVICO", "POR OBJETO", "EQUIPAMENTO",
                     "VEICULO", "LEITO", "PONTO DE REDE", "QUANT. DE CHAMADOS", "CONSULTA MEDICA", "ASSINATURA", "BOLSA", "CAIXA POSTAL",
                     "DIARIA FRANQUIA HAB", "MEGABYTE", "GIGABYTE", "TERABYTE", "TERABYTE/MES"), False)}

MINIMO_DE_COMPRAS = 10  # decisão, não medida: com menos, uma compra de muitos itens pesa demais
# Q3/Q1 que três quartos dos grupos de materiais não passam. A medição 22 refaz a conta e para se der outro número.
VARIACAO_MAXIMA_ENTRE_PRECOS = 3.12
VARIACAO_MAXIMA_ENTRE_COMPRAS = 2.46

# O código do critério na consulta. O número é o do PNCP, e o nome dele vem do módulo de contratações. Só o 4 apareceu além dos que os
# materiais já têm; outro para a leitura.
CRITERIOS_SO_DE_SERVICO = {"4": "técnica e preço"}
CRITERIOS = (PRECO_UNITARIO, MAIOR_DESCONTO, NAO_CONFIRMADO, *CRITERIOS_SO_DE_SERVICO.values())

SEM_PRECO, SEM_UNIDADE = "preço zero", "sem unidade"
UNIDADE_QUE_NAO_MEDE, QUANTIDADE_UM = "unidade que não mede o serviço", "quantidade 1 ou menos"
MOTIVOS = (*CRITERIOS[1:], SEM_PRECO, SEM_UNIDADE, UNIDADE_QUE_NAO_MEDE, QUANTIDADE_UM)

POUCOS_PRECOS, POUCAS_COMPRAS = "poucos preços", "poucas compras"
VARIA_ENTRE_PRECOS, VARIA_ENTRE_COMPRAS = "varia demais entre os preços", "varia demais entre as compras"

# EX é o exterior, como nos materiais: a fonte traz compras de órgãos federais fora do país.
UFS = UFS_DO_BRASIL | {"EX"}

VERSAO_FORMATO = 1
_CAMPOS_DA_SERIE = {"versao_formato", "fonte", "consultas", "precos", "sha256_conteudo"}
_CAMPOS_DA_CONSULTA = {"codigo", "url", "coletado_em", "sha256", "registros_na_fonte", "registros_lidos"}
_COMPRA = re.compile(r"[0-9]{16,17}")
_UASG = re.compile(r"[0-9]{6}")
_DIA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_HORA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_URL = re.compile(r"https://dadosabertos\.compras\.gov\.br/modulo-pesquisa-preco/3_consultarServico\?[A-Za-z0-9=&]+")


class ServicoInvalido(ValueError):
    """Registro ou arquivo fora do contrato. A mensagem diz a chave e o campo, nunca o conteúdo."""


class PrecoDeServico(NamedTuple):
    """Um preço de serviço, sem nada do fornecedor nem texto livre. `unidade` é None quando a fonte não informa."""
    registro: int
    compra: str
    codigo: int
    data: str
    preco: float
    quantidade: float
    unidade: str | None
    criterio: str
    uf: str
    uasg: str
    esfera: str | None


# ---------- contrato ----------

def _recusar(motivo: str):
    raise ServicoInvalido(motivo) from None


def _natural(valor) -> bool:
    return type(valor) is int and valor >= 0


def _numero(valor) -> bool:
    return type(valor) in (int, float) and math.isfinite(valor) and valor >= 0


def _dia(valor) -> bool:
    try:
        return isinstance(valor, str) and _DIA.fullmatch(valor) is not None and bool(date.fromisoformat(valor))
    except ValueError:
        return False


def _casa(desenho: re.Pattern, valor) -> bool:
    return isinstance(valor, str) and desenho.fullmatch(valor) is not None


def _uf(valor) -> bool:
    return isinstance(valor, str) and valor in UFS


def normalizar(registro: dict) -> PrecoDeServico:
    """O registro da fonte, conferido e só com o que serve à comparação."""
    if not isinstance(registro, dict) or not _natural(registro.get("idItemCompra")):
        _recusar("Registro de serviço sem idItemCompra inteiro")
    chave = registro["idItemCompra"]

    def exigir(certo: bool, campo: str) -> None:
        if not certo:
            _recusar(f"Registro {chave}: {campo} fora do contrato")

    if faltam := CAMPOS - registro.keys():
        _recusar(f"Registro {chave}: falta {', '.join(sorted(faltam))}")
    exigir(_natural(registro["codigoItemCatalogo"]), "codigoItemCatalogo")
    exigir(_casa(_UASG, registro["codigoUasg"]), "codigoUasg")
    exigir(_casa(_COMPRA, registro["idCompra"]), "idCompra")
    compra = registro["idCompra"].zfill(17)
    exigir(compra.startswith(registro["codigoUasg"]), "idCompra")
    exigir(_dia(registro["dataCompra"]), "dataCompra")
    for campo in ("precoUnitario", "quantidade", "percentualMaiorDesconto"):
        exigir(_numero(registro[campo]), campo)
    exigir(_uf(registro["estado"]), "estado")
    exigir(registro["esfera"] is None or isinstance(registro["esfera"], str), "esfera")
    exigir(registro["nomeUnidadeMedida"] is None or isinstance(registro["nomeUnidadeMedida"], str), "nomeUnidadeMedida")
    unidade = normalizar_unidade(registro["nomeUnidadeMedida"]) or None
    exigir(unidade is None or unidade in UNIDADES, "nomeUnidadeMedida")
    codigo = registro["criterioJulgamento"]
    criterio = CRITERIOS_SO_DE_SERVICO.get(codigo.strip()) if isinstance(codigo, str) else None
    try:
        criterio = criterio or classe_do_criterio(registro)
    except CriterioDesconhecido:
        exigir(False, "criterioJulgamento")
    return PrecoDeServico(chave, compra, registro["codigoItemCatalogo"], registro["dataCompra"], float(registro["precoUnitario"]),
                          float(registro["quantidade"]), unidade, criterio, registro["estado"], registro["codigoUasg"], registro["esfera"])


# ---------- comparação ----------

def motivo_de_fora(preco: PrecoDeServico) -> str | None:
    """Por que o preço não entra na comparação, ou None. Vale o primeiro da ordem de MOTIVOS."""
    if preco.criterio != PRECO_UNITARIO:
        return preco.criterio
    if preco.preco <= 0:
        return SEM_PRECO
    if preco.unidade is None:
        return SEM_UNIDADE
    if not UNIDADES[preco.unidade]:
        return UNIDADE_QUE_NAO_MEDE
    return QUANTIDADE_UM if preco.quantidade <= 1 else None


class Variacao(NamedTuple):
    """Quanto variam os preços de um grupo, todos acima de zero. As duas razões são entre o terceiro e o primeiro quartil.

    Razão None é a que não cabe num float: a variação passa de qualquer limite.
    """
    precos: int
    compras: int
    mediana: float
    entre_precos: float | None
    entre_compras: float | None


def medir_variacao(precos: Iterable[tuple[str, float]]) -> Variacao:
    """A variação de pares (compra, preço). Serve também aos materiais, para a comparação ser com a mesma conta."""
    por_compra = defaultdict(list)
    for compra, preco in precos:
        por_compra[compra].append(preco)
    dos_precos = resumo([preco for valores in por_compra.values() for preco in valores])
    das_compras = resumo([resumo(valores)["mediana"] for valores in por_compra.values()])
    return Variacao(dos_precos["n"], len(por_compra), dos_precos["mediana"], dos_precos["razao_q3_q1"], das_compras["razao_q3_q1"])


def tem_o_minimo(variacao: Variacao) -> bool:
    return variacao.precos >= MINIMO_PARA_REGRA and variacao.compras >= MINIMO_DE_COMPRAS


def motivo_do_grupo(variacao: Variacao) -> str | None:
    """Por que o grupo não é comparável, ou None. Não pergunta se cada preço devia estar nele: isso é com `motivo_de_fora`."""
    if not tem_o_minimo(variacao):
        return POUCOS_PRECOS if variacao.precos < MINIMO_PARA_REGRA else POUCAS_COMPRAS
    if variacao.entre_precos is None or variacao.entre_precos > VARIACAO_MAXIMA_ENTRE_PRECOS:
        return VARIA_ENTRE_PRECOS
    return VARIA_ENTRE_COMPRAS if variacao.entre_compras is None or variacao.entre_compras > VARIACAO_MAXIMA_ENTRE_COMPRAS else None


class Grupo(NamedTuple):
    """Os preços que se comparam num código e numa unidade. `motivo` diz por que o grupo não serve, ou é None."""
    codigo: int
    unidade: str
    variacao: Variacao
    motivo: str | None


def avaliar(precos: Iterable[PrecoDeServico]) -> list[Grupo]:
    """Os grupos formados pelos preços que entram na comparação, por código e unidade. Só os de `motivo` None são comparáveis."""
    grupos = defaultdict(list)
    for preco in precos:
        if motivo_de_fora(preco) is None:
            grupos[preco.codigo, preco.unidade].append((preco.compra, preco.preco))
    variacoes = {chave: medir_variacao(grupos[chave]) for chave in sorted(grupos)}
    return [Grupo(*chave, variacao, motivo_do_grupo(variacao)) for chave, variacao in variacoes.items()]


# ---------- série em JSON ----------

@dataclass(frozen=True)
class SerieDeServicos:
    """Os preços lidos e de que consulta veio cada código. É material de trabalho, não de publicação."""
    precos: tuple[PrecoDeServico, ...]
    consultas: tuple[dict, ...]

    @cached_property
    def conteudo(self) -> dict:
        """O que vai para o arquivo, com o resumo criptográfico do resto."""
        campos = {"versao_formato": VERSAO_FORMATO, "fonte": FONTE, "consultas": list(self.consultas),
                  "precos": [preco._asdict() for preco in self.precos]}
        canonico = json.dumps(campos, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return {**campos, "sha256_conteudo": hashlib.sha256(canonico.encode("utf-8")).hexdigest()}


def _consulta_valida(consulta) -> bool:
    return (isinstance(consulta, dict) and set(consulta) == _CAMPOS_DA_CONSULTA and _natural(consulta["codigo"])
            and _casa(_URL, consulta["url"]) and _casa(_HORA, consulta["coletado_em"]) and _casa(_SHA256, consulta["sha256"])
            and _natural(consulta["registros_na_fonte"]) and _natural(consulta["registros_lidos"])
            and consulta["registros_lidos"] <= consulta["registros_na_fonte"])


def _preco_valido(preco: PrecoDeServico) -> bool:
    return (_natural(preco.registro) and _natural(preco.codigo) and _dia(preco.data) and _numero(preco.preco) and _numero(preco.quantidade)
            and _casa(_UASG, preco.uasg) and isinstance(preco.compra, str) and len(preco.compra) == 17 and _casa(_COMPRA, preco.compra)
            and preco.compra.startswith(preco.uasg) and _uf(preco.uf) and (preco.esfera is None or isinstance(preco.esfera, str))
            and (preco.unidade is None or (isinstance(preco.unidade, str) and preco.unidade in UNIDADES))
            and preco.criterio in CRITERIOS)


def montar(precos: Iterable[PrecoDeServico], consultas: Iterable[dict]) -> SerieDeServicos:
    """A série em ordem estável, com a chave única e a conta de cada consulta conferida."""
    precos, consultas = list(precos), list(consultas)
    if not consultas or not all(map(_consulta_valida, consultas)):
        _recusar("A série de serviços não diz direito de onde veio")
    if not all(map(_preco_valido, precos)):
        _recusar("A série de serviços tem um registro fora do contrato")
    if len({preco.registro for preco in precos}) != len(precos):
        _recusar("A série de serviços tem um registro repetido")
    por_codigo = {consulta["codigo"]: consulta["registros_lidos"] for consulta in consultas}
    lidos = dict.fromkeys(por_codigo, 0)
    for preco in precos:
        if preco.codigo not in lidos:
            _recusar("A série de serviços tem um código que nenhuma consulta pediu")
        lidos[preco.codigo] += 1
    if len(por_codigo) != len(consultas) or lidos != por_codigo:
        _recusar("A série de serviços não tem a quantidade de registros que as consultas dizem")
    return SerieDeServicos(tuple(sorted(precos, key=lambda preco: (preco.codigo, preco.registro))),
                           tuple(sorted(consultas, key=lambda consulta: consulta["codigo"])))


def salvar(serie: SerieDeServicos, caminho: Path) -> None:
    """Grava a série num JSON, em `dados/` ou fora de qualquer repositório. A gravação é inteira ou nenhuma."""
    caminho = Path(caminho).resolve()
    if caminho.suffix != ".json" or em_pasta_versionada(caminho):
        raise ValueError("A série de serviços vai para um arquivo .json em dados/ ou fora de qualquer repositório")
    caminho.parent.mkdir(parents=True, exist_ok=True)
    provisorio = caminho.with_suffix(".tmp")
    texto = json.dumps(serie.conteudo, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    try:
        provisorio.write_text(texto + "\n", encoding="utf-8", newline="\n")
        provisorio.replace(caminho)
    finally:
        provisorio.unlink(missing_ok=True)


def carregar(caminho: Path) -> SerieDeServicos:
    """A série de um arquivo de `salvar`, conferida inteira de novo. O conteúdo tem de dar o mesmo resumo criptográfico."""
    try:
        conteudo = json.loads(Path(caminho).read_text(encoding="utf-8"), object_pairs_hook=_sem_chave_repetida)
    except OSError:
        _recusar("O arquivo da série de serviços não pôde ser lido")
    except (ValueError, RecursionError):
        _recusar("O arquivo da série de serviços não é um JSON válido")
    if not isinstance(conteudo, dict) or set(conteudo) != _CAMPOS_DA_SERIE or type(conteudo["versao_formato"]) is not int \
            or conteudo["versao_formato"] != VERSAO_FORMATO:
        _recusar("O arquivo da série de serviços não é deste formato")
    consultas, linhas = conteudo["consultas"], conteudo["precos"]
    if not isinstance(consultas, list) or not isinstance(linhas, list) \
            or not all(isinstance(linha, dict) and set(linha) == set(PrecoDeServico._fields) for linha in linhas):
        _recusar("O arquivo da série de serviços tem uma lista ou um registro com outros campos")
    serie = montar((PrecoDeServico(**linha) for linha in linhas), consultas)
    if json.dumps(serie.conteudo, sort_keys=True) != json.dumps(conteudo, sort_keys=True):
        _recusar("O conteúdo da série de serviços não bate com o resumo criptográfico dela")
    return serie
