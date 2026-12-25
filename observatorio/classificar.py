"""Classe de material de um item que a fonte publicou sem código, por semelhança de texto. Só biblioteca padrão, sem rede.

Como decide
-----------
O modelo é uma lista de textos com classe conhecida: nomes do catálogo de materiais e descrições de itens com código. A
descrição nova é comparada com todos por TF-IDF e cosseno, e cada classe vale o que vale o texto mais parecido dela. No cálculo:

- só entram palavras sem nenhum algarismo. Número costuma mudar o produto, não a classe, e os algarismos de um documento ou
  telefone colado na descrição não chegam ao modelo;
- a palavra do começo pesa mais que a do fim, porque a descrição costuma abrir com o nome do material;
- palavra que o modelo não conhece conta no tamanho do texto e por isso baixa a confiança;
- palavra que vem de uma compra só, e não está no catálogo, fica fora do modelo.

A classe só sai com as duas condições: semelhança de `confianca_minima` ou mais e distância de `margem_minima` ou mais para a
segunda classe. Fora disso o item fica sem classe, com o motivo. A confiança é uma semelhança de 0 a 1, não uma probabilidade de
acerto: quanto cada valor acerta está na medição 19.

Informado e inferido
--------------------
`anotar` é a única forma de pôr uma inferência num registro. Se o registro traz código, PDM, grupo ou classe da fonte, ela não
infere nada e ainda retira uma inferência anterior. Nos outros, o resultado vai só para os CAMPOS_DA_INFERENCIA, e os campos da
fonte ficam como vieram, inclusive vazios. Classe de material não serve para serviço, que a fonte separa em outro campo.

O arquivo do modelo é JSON, com os textos já reduzidos a palavras soltas. `carregar` confere tudo de novo, e a versão é o resumo
do conteúdo: arquivo mexido não abre. O modelo guarda texto de item e fica em `dados/`, fora do Git.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import NamedTuple

from investigacao.texto import sem_acentos

FORMATO = 1
METODO = "texto mais parecido de cada classe, TF-IDF com cosseno"
COMPRAS_POR_PALAVRA = 2  # palavra fora do catálogo precisa aparecer em duas compras para entrar no modelo
CASAS = 6  # a semelhança é arredondada aqui, para o último bit da conta não decidir um empate

CONFIANCA_BAIXA = "confiança abaixo do limiar"
EMPATE = "empate entre classes"
DESCRICAO_VAZIA = "descrição vazia"
NAO_E_MATERIAL = "não é material"

# Nomes do acervo, das duas consultas do Compras.gov.br e do PNCP para o que o órgão informou.
CAMPOS_INFORMADOS = ("codigo", "pdm", "classe", "grupo", "codItemCatalogo", "codigoItemCatalogo", "codigoPdm", "codigoClasse", "codigoGrupo",
                     "catalogoCodigoItem")
CAMPOS_DO_TIPO = ("materialOuServico", "materialOuServicoNome", "tipo")
CAMPOS_DA_INFERENCIA = ("classe_inferida", "confianca", "margem", "motivo", "origem", "metodo", "versao_modelo")
INFERIDO = "inferido"

_PALAVRAS_VAZIAS = frozenset("ao aos as com da das de do dos em na nas no nos ou os para pela pelas pelo pelos por que se sem um uma".split())
_SEPARADOR = re.compile(r"[^a-z0-9]+")
_PALAVRA = re.compile(r"[a-z]{2,}")
_CAMPOS_DO_ARQUIVO = {"formato", "metodo", "versao", "parametros", "documentos"}


class ModeloInvalido(ValueError):
    """Os dados do treino ou o arquivo do modelo não seguem o contrato."""


class CampoOcupado(ValueError):
    """O registro já usa, para outra coisa, o nome de um campo da inferência."""


class Exemplo(NamedTuple):
    """Descrição de um item com classe informada pelo órgão, e a compra de onde veio."""
    texto: str
    classe: int
    compra: str


class Resultado(NamedTuple):
    """`classe` é None quando não há segurança, e `motivo` diz por quê."""
    classe: int | None
    confianca: float
    margem: float
    motivo: str | None


@dataclass(frozen=True)
class Parametros:
    """Limites da decisão e peso da posição: a palavra de ordem i (a partir de zero) vale 1 / (1 + peso × i)."""
    confianca_minima: float
    margem_minima: float
    peso_da_posicao: float

    def __post_init__(self):
        for campo, valor in asdict(self).items():
            if not isinstance(valor, (int, float)) or isinstance(valor, bool) or not math.isfinite(valor) or valor < 0:
                raise ModeloInvalido(f"{campo} precisa ser um número maior ou igual a zero")
            object.__setattr__(self, campo, float(valor))  # 1 e 1.0 dão o mesmo arquivo e a mesma versão
        if not 0 < self.confianca_minima <= 1 or self.margem_minima > 1:
            raise ModeloInvalido("confianca_minima fica entre 0, sem incluir, e 1; margem_minima, entre 0 e 1")


def normalizar(texto) -> tuple[str, ...]:
    """Palavras na ordem do texto, sem acento, sem repetição, sem palavra vazia e sem nada que tenha algarismo.

    O que não é texto não é descrição: um NaN não vira a palavra "nan".
    """
    pedacos = _SEPARADOR.split(sem_acentos(texto if isinstance(texto, str) else "").lower())
    return tuple(dict.fromkeys(palavra for palavra in pedacos if _PALAVRA.fullmatch(palavra) and palavra not in _PALAVRAS_VAZIAS))


def decidir(candidatas: list[tuple[int, float]], confianca_minima: float, margem_minima: float) -> Resultado:
    """A decisão a partir das classes mais parecidas, da maior semelhança para a menor. Semelhança igual é sempre empate."""
    if not candidatas:
        return Resultado(None, 0.0, 0.0, CONFIANCA_BAIXA)
    classe, confianca = candidatas[0]
    margem = round(confianca - (candidatas[1][1] if len(candidatas) > 1 else 0.0), CASAS)
    if confianca < confianca_minima:
        return Resultado(None, confianca, margem, CONFIANCA_BAIXA)
    if margem <= 0 or margem < margem_minima:
        return Resultado(None, confianca, margem, EMPATE)
    return Resultado(classe, confianca, margem, None)


class Modelo:
    """Textos com classe e o índice de palavras montado a partir deles. Use `treinar` ou `carregar`."""

    def __init__(self, documentos: Iterable[tuple[tuple[str, ...], int]], parametros: Parametros):
        self.documentos = tuple(sorted(set(documentos)))
        self.parametros = parametros
        if not self.documentos:
            raise ModeloInvalido("O modelo ficou sem nenhum documento com palavra útil")
        em_quantos = Counter(palavra for palavras, _ in self.documentos for palavra in palavras)
        total = len(self.documentos)
        self._raridade = {palavra: math.log((1 + total) / (1 + n)) + 1 for palavra, n in em_quantos.items()}
        self._raridade_maxima = math.log(1 + total) + 1  # a de uma palavra que o modelo não conhece
        indice = defaultdict(list)
        for numero, (palavras, _) in enumerate(self.documentos):
            for palavra, peso in self._pesos(palavras).items():
                indice[palavra].append((numero, peso))
        self._indice = dict(indice)
        self.versao = hashlib.sha256(self._conteudo().encode("utf-8")).hexdigest()[:16]

    def _pesos(self, palavras: tuple[str, ...]) -> dict[str, float]:
        pesos = {palavra: self._raridade.get(palavra, self._raridade_maxima) / (1 + self.parametros.peso_da_posicao * posicao)
                 for posicao, palavra in enumerate(palavras)}
        tamanho = math.sqrt(sum(peso * peso for peso in pesos.values()))
        return {palavra: peso / tamanho for palavra, peso in pesos.items()}

    def candidatas(self, texto) -> list[tuple[int, float]]:
        """As duas classes mais parecidas, com a semelhança de cada uma. No empate, a de código menor vem primeiro."""
        semelhancas = defaultdict(float)
        for palavra, peso in self._pesos(normalizar(texto)).items():
            for numero, outro in self._indice.get(palavra, ()):
                semelhancas[numero] += peso * outro
        por_classe = {}
        for numero, semelhanca in semelhancas.items():
            classe = self.documentos[numero][1]
            if semelhanca > por_classe.get(classe, 0.0):
                por_classe[classe] = semelhanca
        arredondadas = ((classe, min(round(semelhanca, CASAS), 1.0)) for classe, semelhanca in por_classe.items())
        return sorted(arredondadas, key=lambda par: (-par[1], par[0]))[:2]

    def classificar(self, texto) -> Resultado:
        if not normalizar(texto):
            return Resultado(None, 0.0, 0.0, DESCRICAO_VAZIA)
        return decidir(self.candidatas(texto), self.parametros.confianca_minima, self.parametros.margem_minima)

    # ---------- arquivo ----------

    def _campos(self) -> dict:
        return {"formato": FORMATO, "metodo": METODO, "parametros": asdict(self.parametros),
                "documentos": [[" ".join(palavras), classe] for palavras, classe in self.documentos]}

    def _conteudo(self) -> str:
        return json.dumps(self._campos(), sort_keys=True, separators=(",", ":"))

    def texto(self) -> str:
        """O arquivo do modelo, com um documento por linha."""
        campos = self._campos()
        cabecalho = {"formato": FORMATO, "metodo": METODO, "versao": self.versao, "parametros": campos["parametros"]}
        documentos = ",\n".join(json.dumps(documento) for documento in campos["documentos"])
        return f'{json.dumps(cabecalho, ensure_ascii=False)[:-1]}, "documentos": [\n{documentos}\n]}}\n'


def treinar(exemplos: Iterable[Exemplo], catalogo: Iterable[tuple[str, int]], parametros: Parametros) -> Modelo:
    """Modelo com os itens de classe informada e os nomes do catálogo, dados como pares (nome, classe).

    Não estima nada: guarda os textos distintos. A ordem de entrada e a repetição não mudam o resultado.
    """
    do_catalogo = [(normalizar(nome), _classe(classe)) for nome, classe in catalogo]
    dos_itens = [(normalizar(exemplo.texto), _classe(exemplo.classe), exemplo.compra) for exemplo in exemplos]
    compras = defaultdict(set)
    for palavras, _, compra in dos_itens:
        for palavra in palavras:
            compras[palavra].add(compra)
    conhecidas = {palavra for palavras, _ in do_catalogo for palavra in palavras}
    conhecidas |= {palavra for palavra, de in compras.items() if len(de) >= COMPRAS_POR_PALAVRA}
    documentos = do_catalogo + [(tuple(palavra for palavra in palavras if palavra in conhecidas), classe) for palavras, classe, _ in dos_itens]
    return Modelo((documento for documento in documentos if documento[0]), parametros)


def _classe(valor) -> int:
    if not isinstance(valor, int) or isinstance(valor, bool) or valor <= 0:
        raise ModeloInvalido("A classe de um texto do treino não é um código")
    return valor


# ---------- registros ----------

def _vazio(valor) -> bool:
    return valor is None or (isinstance(valor, str) and not valor.strip())


def informado(registro: dict) -> bool:
    """Se a fonte trouxe código, PDM, grupo ou classe. Zero ou NaN conta como informado: na dúvida, não se infere nada."""
    return any(not _vazio(registro.get(campo)) for campo in CAMPOS_INFORMADOS)


def _servico(registro: dict) -> bool:
    return any(sem_acentos(str(registro.get(campo))).strip().upper() in ("S", "SERVICO") for campo in CAMPOS_DO_TIPO)


def anotar(registro: dict, modelo: Modelo, campo: str = "descricao") -> dict:
    """Cópia do registro com a inferência nos CAMPOS_DA_INFERENCIA, ou sem ela quando a fonte informou o código ou a classe.

    Nenhum outro campo muda. `origem` só é "inferido" quando saiu uma classe; na recusa, `motivo` diz por que não saiu.
    """
    anotado = _sem_inferencia(registro)
    if informado(anotado):
        return anotado
    if _servico(anotado):
        resultado = Resultado(None, 0.0, 0.0, NAO_E_MATERIAL)
    else:
        resultado = modelo.classificar(anotado[campo])
    return {**anotado, "classe_inferida": resultado.classe, "confianca": resultado.confianca, "margem": resultado.margem,
            "motivo": resultado.motivo, "origem": None if resultado.classe is None else INFERIDO, "metodo": METODO,
            "versao_modelo": modelo.versao}


def _sem_inferencia(registro: dict) -> dict:
    """Cópia sem a inferência anterior. Campo com esse nome que não veio de `anotar` é da fonte, e não se apaga dado da fonte."""
    presentes = [campo for campo in CAMPOS_DA_INFERENCIA if campo in registro]
    if presentes and (len(presentes) < len(CAMPOS_DA_INFERENCIA) or registro["origem"] not in (None, INFERIDO)):
        raise CampoOcupado(f"O registro já tem o campo {presentes[0]}, que não veio da classificação")
    return {campo: valor for campo, valor in registro.items() if campo not in CAMPOS_DA_INFERENCIA}


# ---------- arquivo do modelo ----------

def gravar(modelo: Modelo, caminho: Path) -> None:
    caminho = Path(caminho)
    caminho.parent.mkdir(parents=True, exist_ok=True)
    provisorio = caminho.with_name(caminho.name + ".parcial")
    provisorio.write_text(modelo.texto(), encoding="utf-8", newline="\n")
    provisorio.replace(caminho)


def _sem_chave_repetida(pares: list[tuple[str, object]]) -> dict:
    if len({chave for chave, _ in pares}) != len(pares):
        raise ValueError
    return dict(pares)


def _documento(linha) -> tuple[tuple[str, ...], int]:
    if not isinstance(linha, list) or len(linha) != 2 or not isinstance(linha[0], str):
        raise ModeloInvalido("O arquivo do modelo tem um documento fora do formato")
    palavras = tuple(linha[0].split(" "))
    if len(set(palavras)) != len(palavras) or not all(_PALAVRA.fullmatch(palavra) for palavra in palavras):
        raise ModeloInvalido("O arquivo do modelo tem um texto que não foi normalizado")
    return palavras, _classe(linha[1])


def carregar(caminho: Path) -> Modelo:
    """O modelo de um arquivo de `gravar`, conferido inteiro. O arquivo é só dado: nada nele é executado."""
    try:
        conteudo = json.loads(Path(caminho).read_bytes().decode("utf-8"), object_pairs_hook=_sem_chave_repetida)
    except OSError:
        raise ModeloInvalido("O arquivo do modelo não pôde ser lido") from None
    except (ValueError, RecursionError):
        raise ModeloInvalido("O arquivo do modelo não é um JSON válido") from None
    if not isinstance(conteudo, dict) or set(conteudo) != _CAMPOS_DO_ARQUIVO:
        raise ModeloInvalido("O arquivo do modelo não tem os campos esperados")
    if type(conteudo["formato"]) is not int or (conteudo["formato"], conteudo["metodo"]) != (FORMATO, METODO):
        raise ModeloInvalido("O arquivo do modelo é de outro formato ou de outro método")
    parametros, documentos = conteudo["parametros"], conteudo["documentos"]
    if not isinstance(parametros, dict) or set(parametros) != set(Parametros.__dataclass_fields__) or not isinstance(documentos, list):
        raise ModeloInvalido("O arquivo do modelo não tem os parâmetros ou os documentos esperados")
    lidos = [_documento(linha) for linha in documentos]
    modelo = Modelo(lidos, Parametros(**parametros))
    if tuple(lidos) != modelo.documentos or conteudo["versao"] != modelo.versao:
        raise ModeloInvalido("O conteúdo do arquivo do modelo não corresponde à versão dele")
    return modelo
