"""Classe de material de um item que a fonte publicou sem código, pela descrição. Só biblioteca padrão, sem rede.

São dois passos, e o segundo só entra onde o primeiro não responde. O resultado diz de qual deles veio.

1. Consulta ao nome do catálogo
-------------------------------
O Compras.gov.br costuma abrir a descrição com o nome do material no catálogo. A classe sai daí quando o nome abre o texto, termina
num limite e está em uma classe só. São limites:

- o fim do texto, ou um separador: vírgula, ponto, ponto e vírgula, fim de parêntese, quebra de linha ou hífen com espaço;
- o rótulo de uma característica do catálogo, como em "Suco apresentação: concentrado". Só vale rótulo que o treino viu em
  duas compras.

Sem o limite, o nome é só o começo de outro: "cadeira de rodas" não é "cadeira", "papel A4" não é "papel". Também não são limite a
barra, o "+", a abertura de parêntese e os dois-pontos colados no nome, porque aí ele é o rótulo de uma característica.

O nome é comparado inteiro, com números, "com", "sem" e "de": "para caneta" não abre com "caneta". Só acento, caixa, pontuação e
repetição não contam.

Vale o nome mais longo. Se ele está em mais de uma classe, a consulta não responde, mesmo que haja um nome mais curto de uma
classe só: o mais curto seria um chute.

2. Semelhança de texto
----------------------
O modelo tem uma lista de textos com classe conhecida: nomes do catálogo de materiais e descrições de itens com código. A
descrição nova é comparada com todos por TF-IDF e cosseno, e cada classe vale o que vale o texto mais parecido dela. No cálculo:

- só entram palavras sem nenhum algarismo. Número costuma mudar o produto, não a classe, e os algarismos de um documento ou
  telefone colado na descrição não chegam ao modelo;
- a palavra do começo pesa mais que a do fim, porque a descrição costuma abrir com o nome do material;
- palavra que o modelo não conhece conta no tamanho do texto e por isso baixa a confiança;
- palavra que vem de uma compra só, e não está no catálogo, fica fora do modelo.

A classe só sai com as duas condições: semelhança de `confianca_minima` ou mais e distância de `margem_minima` ou mais para a
segunda classe. Fora disso o item fica sem classe, com o motivo.

A confiança é uma semelhança de 0 a 1, não uma probabilidade de acerto. Na consulta ela é 1, porque o nome bate inteiro. Quanto cada
passo e cada valor acertam está na medição 19.

Informado e inferido
--------------------
`anotar` é a única forma de pôr uma inferência num registro. Se o registro traz código, PDM, grupo ou classe da fonte, ela não
infere nada e ainda retira uma inferência anterior. Nos outros, o resultado vai só para os CAMPOS_DA_INFERENCIA, e os campos da
fonte ficam como vieram, inclusive vazios. Classe de material não serve para serviço, que a fonte separa em outro campo.

O arquivo do modelo é JSON: nomes do catálogo com a classe, rótulos e textos de itens já reduzidos a palavras soltas. `carregar`
confere tudo de novo, e a versão é o resumo do conteúdo: arquivo mexido não abre. O modelo guarda texto de item e fica em `dados/`, fora do Git.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import NamedTuple

from investigacao.comum import em_pasta_versionada
from investigacao.texto import sem_acentos

FORMATO = 3  # o 1 não tinha a consulta, e o 2 guardava o nome do catálogo sem "de", "com" e "sem"
CONSULTA = "nome exato do catálogo"
SEMELHANCA = "texto mais parecido de cada classe, TF-IDF com cosseno"
METODO = f"{CONSULTA}; sem ele, {SEMELHANCA}"
COMPRAS_POR_PALAVRA = 2  # palavra fora do catálogo, ou rótulo, precisa aparecer em duas compras para entrar no modelo
CASAS = 6  # a semelhança é arredondada aqui, para o último bit da conta não decidir um empate

CONFIANCA_BAIXA = "confiança abaixo do limiar"
EMPATE = "empate entre classes"
DESCRICAO_VAZIA = "descrição vazia"
NAO_E_MATERIAL = "não é material"

# Nomes do acervo, das duas consultas do Compras.gov.br e do PNCP para o que o órgão informou.
CAMPOS_INFORMADOS = ("codigo", "pdm", "classe", "grupo", "codItemCatalogo", "codigoItemCatalogo", "codigoPdm", "codigoClasse", "codigoGrupo",
                     "catalogoCodigoItem")
CAMPOS_DO_TIPO = ("materialOuServico", "materialOuServicoNome", "tipo")
CAMPOS_DA_INFERENCIA = ("classe_inferida", "confianca", "margem", "motivo", "origem", "metodo", "nome_no_catalogo", "versao_modelo")
INFERIDO = "inferido"

_PALAVRAS_VAZIAS = frozenset("ao aos as com da das de do dos em na nas no nos ou os para pela pelas pelo pelos por que se sem um uma".split())
_SEPARADOR = re.compile(r"[^a-z0-9]+")
_PALAVRA = re.compile(r"[a-z]{2,}")
_TERMO = re.compile(r"[a-z0-9]+")
_MARCA = re.compile(r"[,;.):\n/+&(]|\s-|-\s")
_NAO_TERMINA_O_NOME = frozenset("/+&(")
_CAMPOS_DO_ARQUIVO = {"formato", "metodo", "versao", "parametros", "rotulos", "catalogo", "itens"}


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
    """`classe` é None quando não há segurança, e `motivo` diz por quê. `metodo` é o passo que decidiu, ou None se nenhum rodou."""
    classe: int | None
    confianca: float
    margem: float
    motivo: str | None
    metodo: str | None = None
    nome_no_catalogo: str | None = None


class Consulta(NamedTuple):
    """Nome do catálogo que abre um texto, sem acento, e as classes em que ele está."""
    nome: str
    classes: tuple[int, ...]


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
    pedacos = _SEPARADOR.split(_plano(texto))
    return tuple(dict.fromkeys(palavra for palavra in pedacos if _PALAVRA.fullmatch(palavra) and palavra not in _PALAVRAS_VAZIAS))


def _plano(texto) -> str:
    return sem_acentos(texto if isinstance(texto, str) else "").lower()


def termos(texto) -> tuple[str, ...]:
    """Tudo o que há no texto além de pontuação, na ordem e sem repetição. No nome de um material, "sem", "A4" e "B 12" contam."""
    return tuple(dict.fromkeys(_TERMO.findall(_plano(texto))))


def _limites_do_nome(plano: str, rotulos: frozenset[str]) -> Iterator[int]:
    """Posições em que um nome que abre o texto pode terminar."""
    inicio = 0
    for marca in _MARCA.finditer(plano):
        if marca.group() in ".," and plano[:marca.start()][-1:].isdigit() and plano[marca.end():][:1].isdigit():
            continue  # 2,5 e 1.000 são números
        if marca.group() == ":":
            palavras = list(_TERMO.finditer(plano, inicio, marca.start()))
            yield from (antes.end() for antes, rotulo in zip(palavras, palavras[1:]) if rotulo.group() in rotulos)
        elif marca.group() not in _NAO_TERMINA_O_NOME:
            yield marca.start()
        inicio = marca.end()
    yield len(plano)


def _rotulos_de(texto) -> set[str]:
    """Primeira palavra de cada característica de um texto no formato do catálogo: "NOME, RÓTULO: VALOR, RÓTULO: VALOR"."""
    primeiras = (_TERMO.search(pedaco.split(":")[0]) for pedaco in _plano(texto).split(",")[1:] if ":" in pedaco)
    return {achado.group() for achado in primeiras if achado and _rotulo_valido(achado.group())}


def _rotulo_valido(rotulo) -> bool:
    return isinstance(rotulo, str) and _PALAVRA.fullmatch(rotulo) is not None and rotulo not in _PALAVRAS_VAZIAS


def decidir(candidatas: list[tuple[int, float]], confianca_minima: float, margem_minima: float) -> Resultado:
    """A decisão da semelhança a partir das classes mais parecidas, da maior semelhança para a menor. Semelhança igual é sempre empate."""
    if not candidatas:
        return Resultado(None, 0.0, 0.0, CONFIANCA_BAIXA, SEMELHANCA)
    classe, confianca = candidatas[0]
    margem = round(confianca - (candidatas[1][1] if len(candidatas) > 1 else 0.0), CASAS)
    if confianca < confianca_minima:
        return Resultado(None, confianca, margem, CONFIANCA_BAIXA, SEMELHANCA)
    if margem <= 0 or margem < margem_minima:
        return Resultado(None, confianca, margem, EMPATE, SEMELHANCA)
    return Resultado(classe, confianca, margem, None, SEMELHANCA)


class Modelo:
    """Nomes do catálogo, rótulos e textos de itens, com o índice de palavras montado a partir deles. Use `treinar` ou `carregar`.

    `itens` traz as palavras de `normalizar` e `catalogo`, os termos de `termos`, sempre com a classe. `documentos` junta os dois e é o que
    a semelhança compara.
    """

    def __init__(self, itens: Iterable[tuple[tuple[str, ...], int]], parametros: Parametros,
                 catalogo: Iterable[tuple[tuple[str, ...], int]] = (), rotulos: Iterable[str] = ()):
        self.catalogo = tuple(sorted(set(catalogo)))
        self.rotulos = tuple(sorted(set(rotulos)))
        self.parametros = parametros
        do_catalogo = {(normalizar(" ".join(nome)), classe) for nome, classe in self.catalogo}
        self.itens = tuple(sorted(set(itens) - do_catalogo))
        self.documentos = tuple(sorted(set(self.itens) | {documento for documento in do_catalogo if documento[0]}))
        classes = defaultdict(list)
        for nome, classe in self.catalogo:
            classes[nome].append(classe)
        self.classes_do_nome = {nome: tuple(varias) for nome, varias in classes.items()}
        self._nome_mais_longo = max(map(len, classes), default=0)
        self._rotulos = frozenset(self.rotulos)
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

    def consultar(self, texto) -> Consulta | None:
        """O nome de catálogo mais longo que abre o texto e termina num limite. Com mais de uma classe, ele não decide nada."""
        achado, plano = None, _plano(texto)
        for fim in _limites_do_nome(plano, self._rotulos):
            nome = termos(plano[:fim])
            if len(nome) > self._nome_mais_longo:
                break
            if nome in self.classes_do_nome:
                achado = nome  # os limites vêm em ordem: o último achado é o mais longo
        return None if achado is None else Consulta(" ".join(achado), self.classes_do_nome[achado])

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
        consulta = self.consultar(texto)
        if consulta and len(consulta.classes) == 1:
            return Resultado(consulta.classes[0], 1.0, 1.0, None, CONSULTA, consulta.nome)
        if not normalizar(texto):
            return Resultado(None, 0.0, 0.0, DESCRICAO_VAZIA)
        return decidir(self.candidatas(texto), self.parametros.confianca_minima, self.parametros.margem_minima)

    # ---------- arquivo ----------

    def _campos(self) -> dict:
        return {"formato": FORMATO, "metodo": METODO, "parametros": asdict(self.parametros), "rotulos": list(self.rotulos),
                "catalogo": [[" ".join(nome), classe] for nome, classe in self.catalogo],
                "itens": [[" ".join(palavras), classe] for palavras, classe in self.itens]}

    def _conteudo(self) -> str:
        return json.dumps(self._campos(), sort_keys=True, separators=(",", ":"))

    def texto(self) -> str:
        """O arquivo do modelo, com um nome ou item por linha."""
        campos = self._campos()
        cabecalho = {"formato": FORMATO, "metodo": METODO, "versao": self.versao, "parametros": campos["parametros"], "rotulos": campos["rotulos"]}
        listas = (f'"{nome}": [\n' + ",\n".join(json.dumps(linha) for linha in campos[nome]) + "\n]" for nome in ("catalogo", "itens"))
        return f'{json.dumps(cabecalho, ensure_ascii=False)[:-1]},\n{",\n".join(listas)}}}\n'


def treinar(exemplos: Iterable[Exemplo], catalogo: Iterable[tuple[str, int]], parametros: Parametros) -> Modelo:
    """Modelo com os itens de classe informada e os nomes do catálogo, dados como pares (nome, classe).

    Não estima nada: guarda os textos distintos. A ordem de entrada e a repetição não mudam o resultado.
    """
    exemplos = list(exemplos)
    nomes = [(termos(nome), _classe(classe)) for nome, classe in catalogo]
    dos_itens = [(normalizar(exemplo.texto), _classe(exemplo.classe)) for exemplo in exemplos]
    conhecidas = {palavra for nome, _ in nomes for palavra in normalizar(" ".join(nome))}
    conhecidas |= _em_varias_compras((normalizar(exemplo.texto), exemplo.compra) for exemplo in exemplos)
    itens = ((tuple(palavra for palavra in palavras if palavra in conhecidas), classe) for palavras, classe in dos_itens)
    return Modelo((item for item in itens if item[0]), parametros, (nome for nome in nomes if nome[0]),
                  _em_varias_compras((_rotulos_de(exemplo.texto), exemplo.compra) for exemplo in exemplos))


def _em_varias_compras(pares: Iterable[tuple[Iterable[str], str]]) -> set[str]:
    compras = defaultdict(set)
    for palavras, compra in pares:
        for palavra in palavras:
            compras[palavra].add(compra)
    return {palavra for palavra, de in compras.items() if len(de) >= COMPRAS_POR_PALAVRA}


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

    Nenhum outro campo muda. `origem` só é "inferido" quando saiu uma classe; na recusa, `motivo` diz por que não saiu. `metodo` separa a
    consulta ao catálogo da semelhança, e `nome_no_catalogo` é o nome achado na consulta.
    """
    anotado = _sem_inferencia(registro)
    if informado(anotado):
        return anotado
    if _servico(anotado):
        resultado = Resultado(None, 0.0, 0.0, NAO_E_MATERIAL)
    else:
        resultado = modelo.classificar(anotado[campo])
    return {**anotado, "classe_inferida": resultado.classe, "confianca": resultado.confianca, "margem": resultado.margem,
            "motivo": resultado.motivo, "origem": None if resultado.classe is None else INFERIDO, "metodo": resultado.metodo,
            "nome_no_catalogo": resultado.nome_no_catalogo, "versao_modelo": modelo.versao}


def _sem_inferencia(registro: dict) -> dict:
    """Cópia sem a inferência anterior. Campo com esse nome que não veio de `anotar` é da fonte, e não se apaga dado da fonte."""
    presentes = [campo for campo in CAMPOS_DA_INFERENCIA if campo in registro]
    if presentes and (len(presentes) < len(CAMPOS_DA_INFERENCIA) or registro["origem"] not in (None, INFERIDO)):
        raise CampoOcupado(f"O registro já tem o campo {presentes[0]}, que não veio da classificação")
    return {campo: valor for campo, valor in registro.items() if campo not in CAMPOS_DA_INFERENCIA}


# ---------- arquivo do modelo ----------

def gravar(modelo: Modelo, caminho: Path) -> None:
    """Grava o modelo em `dados/` ou fora de qualquer repositório, porque ele guarda texto de item. A gravação é inteira ou nenhuma."""
    caminho = Path(caminho).resolve()
    if em_pasta_versionada(caminho):
        raise ValueError("O modelo vai para um arquivo em dados/ ou fora de qualquer repositório")
    caminho.parent.mkdir(parents=True, exist_ok=True)
    provisorio = caminho.with_name(caminho.name + ".parcial")
    try:
        provisorio.write_text(modelo.texto(), encoding="utf-8", newline="\n")
        provisorio.replace(caminho)
    finally:
        provisorio.unlink(missing_ok=True)


def _sem_chave_repetida(pares: list[tuple[str, object]]) -> dict:
    if len({chave for chave, _ in pares}) != len(pares):
        raise ValueError
    return dict(pares)


def _linha(linha, reduzir) -> tuple[tuple[str, ...], int]:
    """Um texto com a classe. `reduzir` é a função que o gerou, e aplicada de novo tem de dar no mesmo."""
    if not isinstance(linha, list) or len(linha) != 2 or not isinstance(linha[0], str):
        raise ModeloInvalido("O arquivo do modelo tem uma linha fora do formato")
    palavras = tuple(linha[0].split(" "))
    if reduzir(linha[0]) != palavras:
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
    parametros, rotulos = conteudo["parametros"], conteudo["rotulos"]
    if not isinstance(parametros, dict) or set(parametros) != set(Parametros.__dataclass_fields__) \
            or not all(isinstance(conteudo[lista], list) for lista in ("rotulos", "catalogo", "itens")):
        raise ModeloInvalido("O arquivo do modelo não tem os parâmetros ou as listas esperadas")
    if not all(map(_rotulo_valido, rotulos)):
        raise ModeloInvalido("O arquivo do modelo tem um rótulo que não foi normalizado")
    itens = tuple(_linha(linha, normalizar) for linha in conteudo["itens"])
    catalogo = tuple(_linha(linha, termos) for linha in conteudo["catalogo"])
    modelo = Modelo(itens, Parametros(**parametros), catalogo, rotulos)
    if (itens, catalogo, tuple(rotulos), conteudo["versao"]) != (modelo.itens, modelo.catalogo, modelo.rotulos, modelo.versao):
        raise ModeloInvalido("O conteúdo do arquivo do modelo não corresponde à versão dele")
    return modelo
