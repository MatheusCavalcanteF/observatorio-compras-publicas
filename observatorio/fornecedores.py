"""Quem fornece: cruzamento com o cadastro do CNPJ, mascaramento e a lista por classe.

As regras são as de `investigacao/privacidade.py` e da medição 16, importadas de lá: cadastro
(natureza, opção pelo MEI, quadro de sócios), sinais de uma pessoa só no registro da compra e nome
exibido pela razão social do cadastro quando a compra traz mais de uma. Só pessoa jurídica
confirmada pelo cadastro sai com nome e CNPJ. Sem o cruzamento, ninguém sai com nome.

Duas proteções são deste módulo, porque só aparecem na montagem dos arquivos:

- filial: se um CNPJ é mascarado por ser de uma pessoa, os outros CNPJs com a mesma raiz também são;
- marca: o texto livre da marca às vezes traz o nome ou o documento do próprio fornecedor. Quando
  isso acontece com fornecedor mascarado, ou quando o texto tem 11 dígitos ou mais, a marca é omitida.

O identificador e a razão social de quem é mascarado ficam só na memória, na `Guarda`, que confere os
arquivos prontos. Nenhuma mensagem de erro deste módulo traz nome, CPF ou CNPJ.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from investigacao.cadastro_cnpj import razoes_sociais

COM_NOME_NA_LISTA = 20
CLASSES_DE_PESSOA = (p.PESSOA_FISICA, p.MEI, p.UMA_PESSOA)
# Palavras que não identificam ninguém e por isso não ligam uma marca a uma razão social.
PALAVRAS_GENERICAS = m16.PALAVRAS_DE_EMPRESA | frozenset(
    "CIA DAS DOS EIRELI INDIVIDUAL LTDA SLU SOCIEDADE UNIPESSOAL".split())
MENOR_PALAVRA = 3

_ONZE_DIGITOS = re.compile(r"(?:[0-9][ ./-]?){10}[0-9]")
_DOCUMENTO = re.compile(r"[0-9A-Z][0-9A-Z./-]*[0-9A-Z]")
# Onze dígitos soltos ou no desenho do CPF: nenhum campo publicado tem esse tamanho, então param a geração.
_FORMA_DE_CPF = re.compile(r"(?<![0-9])(?:[0-9]{11}|[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2})(?![0-9])")
_RAIZ_PONTUADA = re.compile(r"(?<![0-9.])[0-9]{2}\.[0-9]{3}\.[0-9]{3}(?![0-9.])")


class CruzamentoIncompleto(RuntimeError):
    """O cadastro local não cobre os fornecedores dos registros."""


# ---------- cadastro ----------

def _sem_razao_social(basicos: frozenset[str]) -> dict[str, str]:
    return {}


@dataclass(frozen=True)
class CadastroDoMes:
    """O que o cruzamento sabe de cada CNPJ básico. `ler_razoes_sociais` só é chamada para quem a regra exibe."""
    mes: str | None = None
    natureza: dict = field(default_factory=dict)
    opcao_mei: dict = field(default_factory=dict)
    socios: dict = field(default_factory=dict)
    repetidos: frozenset = frozenset()
    ler_razoes_sociais: Callable[[frozenset[str]], dict[str, str]] = _sem_razao_social


SEM_CADASTRO = CadastroDoMes()  # nenhum CNPJ confirmado: todos ficam mascarados


def _razoes_sociais_em_disco(manifesto: dict, pasta: Path | None = None) -> Callable[[frozenset[str]], dict[str, str]]:
    """Leitor das razões sociais em Empresas, na pasta do mês da investigação ou em `pasta`. O texto fica só na memória."""
    def ler(basicos: frozenset[str]) -> dict[str, str]:
        do_cadastro: dict[str, str] = {}
        for registro in m15._arquivos_do_grupo(manifesto, "Empresas"):
            parte = m15.ler_conferido(m15._caminho_do_registro(registro, pasta), registro["sha256"],
                                      lambda blocos: razoes_sociais(blocos, basicos, nome=registro["nome"]))
            if set(parte) & set(do_cadastro):
                raise CruzamentoIncompleto("Um CNPJ básico pedido aparece em dois arquivos de Empresas")
            do_cadastro.update(parte)
        return do_cadastro
    return ler


def cadastro_local(registros: dict[int, dict]) -> CadastroDoMes:
    """O cadastro do mês já em disco: os intermediários da medição 16 e os arquivos de Empresas.

    Nada é baixado. Se algum fornecedor dos registros não passou pelo cruzamento, a leitura para.
    """
    conferencia = m15._ler_json(m16.CONFERENCIA, "conferir da medição 16")
    leitura = m15._ler_json(m16.SOCIOS, "socios da medição 16")
    manifesto = m15._ler_json(m15.MANIFESTO, "baixar da medição 15")
    basicos = m16.interesse(m16.agrupar_fornecedores(registros))
    if not basicos <= set(conferencia["interesse"]) or not basicos <= set(leitura["interesse"]):
        raise CruzamentoIncompleto("Há fornecedor que não passou pelo cruzamento: rode 'conferir' e 'socios' da medição 16")
    return CadastroDoMes(mes=m15.MES, natureza=conferencia["natureza"], opcao_mei=conferencia["opcao_mei"],
                         socios=leitura["contagem"], repetidos=frozenset(conferencia["basicos_repetidos_em_empresas"]),
                         ler_razoes_sociais=_razoes_sociais_em_disco(manifesto))


def cadastro_do_mes(pasta_cnpj: Path, registros: dict[int, dict], coleta: Path | None = None) -> CadastroDoMes:
    """O cadastro de uma pasta mensal preparada por `cnpj.py`, para qualquer carga. Não usa a rede.

    `coleta` é a pasta de onde vieram os registros e só entra no comando que a mensagem de erro sugere.
    """
    from observatorio import cnpj  # aqui dentro porque cnpj.py importa este módulo
    return cnpj.carregar_cadastro(pasta_cnpj, registros, coleta)


# ---------- guarda do que não pode sair ----------

def _palavras(texto: str) -> list[str]:
    return m16._nome_comparavel(texto).split()


def _sem_digitos_nas_pontas(palavras: list[str]) -> list[str]:
    """Remove blocos só de algarismos do início e do fim (como raiz de CNPJ ou CPF no nome de MEI)."""
    inicio, fim = 0, len(palavras)
    while inicio < fim and palavras[inicio].isdigit():
        inicio += 1
    while fim > inicio and palavras[fim - 1].isdigit():
        fim -= 1
    return palavras[inicio:fim]


class _Nomes:
    """Procura uma lista de nomes num texto, por palavras inteiras, sem acento, pontuação e caixa.

    Nome de uma palavra só vale quando é o texto inteiro: no meio de uma descrição, "comercial" é só
    uma palavra. Com `sem_digitos_nas_pontas=True`, também guarda o nome sem algarismos no início ou
    no fim (padrão de MEI e empresário individual), para que o nome sozinho não passe pela guarda.
    """

    def __init__(self, nomes, sem_digitos_nas_pontas: bool = False):
        self.por_primeira: dict[str, set[tuple[str, ...]]] = defaultdict(set)
        for nome in nomes:
            base = _palavras(nome)
            variantes = [base]
            if sem_digitos_nas_pontas:
                limpo = _sem_digitos_nas_pontas(base)
                if limpo and limpo != base:
                    variantes.append(limpo)
            for lista in variantes:
                palavras = tuple(lista)
                if palavras and len("".join(palavras)) >= m16.TAMANHO_MINIMO_PARA_VARRER:
                    self.por_primeira[palavras[0]].add(palavras)

    def tamanho_em(self, palavras: list[str], inicio: int) -> int:
        """Quantas palavras tem o nome mais longo que começa em `inicio`; 0 se nenhum."""
        return max((len(nome) for nome in self.por_primeira.get(palavras[inicio], ())
                    if (len(nome) > 1 or len(palavras) == 1)
                    and tuple(palavras[inicio:inicio + len(nome)]) == nome), default=0)


class Guarda:
    """Nomes e documentos dos fornecedores mascarados, para conferir marcas e arquivos prontos."""

    def __init__(self, nomes_mascarados=(), documentos_mascarados=(), nomes_exibidos=()):
        self._mascarados = _Nomes(nomes_mascarados, sem_digitos_nas_pontas=True)
        self._exibidos = _Nomes(nomes_exibidos)
        self._documentos, self._raizes = set(), set()
        for documento, forma in documentos_mascarados:
            if documento in m16.MARCADORES or len(documento) < m16.TAMANHO_MINIMO_PARA_VARRER:
                continue
            self._documentos.add(documento)
            if forma in m16.FORMAS_DE_CNPJ:
                self._raizes.add(documento[:8])

    def traz_nome(self, texto: str) -> bool:
        """Algum nome mascarado aparece inteiro no texto."""
        palavras = _palavras(texto)
        return any(self._mascarados.tamanho_em(palavras, i) for i in range(len(palavras)))

    def achado(self, texto: str) -> str | None:
        """O que vazou num texto pronto ("nome", "documento" ou "raiz de CNPJ"), ou None.

        Um nome mascarado que faz parte do nome de um fornecedor exibido não conta: o texto ali é o
        nome de quem pode aparecer.
        """
        maiusculo = texto.upper()
        if _FORMA_DE_CPF.search(maiusculo) or any(
                re.sub(r"[./-]", "", trecho) in self._documentos for trecho in _DOCUMENTO.findall(maiusculo)):
            return "documento"
        if any(raiz.replace(".", "") in self._raizes for raiz in _RAIZ_PONTUADA.findall(maiusculo)):
            return "raiz de CNPJ"
        palavras, i = _palavras(texto), 0
        while i < len(palavras):
            exibido = self._exibidos.tamanho_em(palavras, i)
            if self._mascarados.tamanho_em(palavras, i) > exibido:
                return "nome"
            i += max(exibido, 1)
        return None


# ---------- classe e nome de cada fornecedor ----------

@dataclass(frozen=True)
class Fornecedores:
    """`publicos[i]` é o que pode sair sobre o fornecedor i; `de_registro` diz qual é o de cada registro.

    O número do fornecedor existe só na memória, para contar fornecedores distintos.
    """
    publicos: list[dict]
    de_registro: dict[int, int]
    nomes_mascarados: dict[int, frozenset[str]]
    guarda: Guarda


def _classe_pelos_registros(dados: dict, registros: dict[int, dict], cadastro: CadastroDoMes) -> str | None:
    """Classe pelo tipo de pessoa e pela natureza que a fonte informar em cada registro (PF, PE, 2135...).

    None quando nenhum registro informa. A pesquisa de preços de hoje não informa; o módulo de
    contratações, sim.
    """
    informados = [registros[chave] for chave in dados["registros"]
                  if registros[chave].get("tipoPessoa") not in (None, "")
                  or registros[chave].get("naturezaJuridicaId") not in (None, "")]
    if not informados:
        return None
    documento = dados["documento"]
    do_cnpj = m16._cadastro(documento[:8], cadastro.natureza, cadastro.opcao_mei, cadastro.socios, cadastro.repetidos) \
        if dados["forma"] in m16.FORMAS_DE_CNPJ else None
    return m16._mais_mascarada({
        p.classificar_fornecedor(documento, r.get("nomeFornecedor"), r.get("tipoPessoa"), r.get("naturezaJuridicaId"), do_cnpj)
        for r in informados})


def _classificar(grupos: dict, registros: dict[int, dict], cadastro: CadastroDoMes) -> tuple[dict, dict]:
    """Classe final de cada fornecedor e a razão social do cadastro dos que passaram pela regra do nome."""
    def pela_medicao_16(dados, marcas=None):
        return m16.classe_do_fornecedor(dados, cadastro.natureza, cadastro.opcao_mei, cadastro.socios,
                                        cadastro.repetidos, marcas)["classe"]

    classe_de = {}
    for chave, dados in grupos.items():
        classes = {pela_medicao_16(dados)}
        informada = _classe_pelos_registros(dados, registros, cadastro)
        if informada is not None and dados["forma"] not in m16.FORMAS_DE_CNPJ:
            classes = {informada}  # sem CNPJ, o tipo de pessoa que a fonte informa diz mais que o formato
        elif informada is not None:
            classes.add(informada)
        classe_de[chave] = m16._mais_mascarada(classes)
    visiveis = m16._visiveis(classe_de, grupos)
    basicos = frozenset(dados["documento"][:8] for dados in visiveis.values())
    do_cadastro = cadastro.ler_razoes_sociais(basicos) if basicos else {}
    marcas = m16.marcar_nomes(visiveis, registros, do_cadastro)
    for chave, dados in visiveis.items():
        classe_de[chave] = pela_medicao_16(dados, marcas)
    # Filiais: a raiz é a mesma empresa, então o que mascara uma por ser de uma pessoa mascara todas.
    de_pessoa = defaultdict(set)
    for chave, dados in grupos.items():
        if dados["forma"] in m16.FORMAS_DE_CNPJ and classe_de[chave] in CLASSES_DE_PESSOA:
            de_pessoa[dados["documento"][:8]].add(classe_de[chave])
    for chave, dados in visiveis.items():
        if dados["documento"][:8] in de_pessoa:
            classe_de[chave] = m16._mais_mascarada(de_pessoa[dados["documento"][:8]])
    return classe_de, do_cadastro


def identificar(registros: dict[int, dict], cadastro: CadastroDoMes = SEM_CADASTRO) -> Fornecedores:
    """Classe, nome e CNPJ que podem sair, por fornecedor distinto.

    Fornecedor distinto é cada CNPJ (filial tem o seu) ou CPF. Onde o identificador não aponta um
    fornecedor só, como a palavra ESTRANGEIRO ou o documento ausente, cada registro conta como um.
    """
    grupos = m16.agrupar_fornecedores(registros)
    classe_de, do_cadastro = _classificar(grupos, registros, cadastro)
    publicos, de_registro, nomes_mascarados = [], {}, {}
    for numero, (chave, dados) in enumerate(sorted(grupos.items())):
        classe = classe_de[chave]
        publico = {"classe": classe, "documento": None, "nome": None, "ressalva": None}
        na_base = do_cadastro.get(dados["documento"][:8]) if dados["forma"] in m16.FORMAS_DE_CNPJ else None
        if classe == p.PESSOA_JURIDICA:
            nome, ressalva = p.nome_para_exibir(
                [(registros[r].get("dataCompra"), registros[r].get("nomeFornecedor")) for r in dados["registros"]], na_base)
            if nome is None:
                raise CruzamentoIncompleto("A regra do nome mascararia um fornecedor que a classe exibe")
            publico.update(documento=dados["documento"], nome=" ".join(nome.split()), ressalva=ressalva)
        else:
            nomes_mascarados[numero] = frozenset(nome for nome in dados["nomes"] | {na_base} if nome)
        publicos.append(publico)
        de_registro.update((registro, numero) for registro in dados["registros"])
    guarda = Guarda(
        nomes_mascarados={nome for nomes in nomes_mascarados.values() for nome in nomes},
        documentos_mascarados={(dados["documento"], dados["forma"]) for chave, dados in grupos.items()
                               if classe_de[chave] != p.PESSOA_JURIDICA},
        nomes_exibidos={publico["nome"] for publico in publicos if publico["nome"]})
    return Fornecedores(publicos, de_registro, nomes_mascarados, guarda)


def marca_identifica(marca: str | None, nomes_do_fornecedor: frozenset[str] | None, guarda: Guarda) -> bool:
    """A marca pode identificar um fornecedor mascarado.

    Vale para 11 dígitos ou mais (CPF, CNPJ), para o nome inteiro de qualquer mascarado e, no
    registro de um mascarado, para uma palavra em comum com a razão social dele. O custo é omitir
    também marcas legítimas, como a do fabricante que vende direto.
    """
    if not marca:
        return False
    if _ONZE_DIGITOS.search(marca) or guarda.traz_nome(marca):
        return True
    if nomes_do_fornecedor is None:
        return False
    do_nome = {palavra for nome in nomes_do_fornecedor for palavra in _palavras(nome)
               if len(palavra) >= MENOR_PALAVRA} - PALAVRAS_GENERICAS
    return bool(do_nome & set(_palavras(marca)))


def aplicar(linhas: list[dict], registros: dict[int, dict], cadastro: CadastroDoMes = SEM_CADASTRO) -> Fornecedores:
    """Preenche as colunas de fornecedor e omite a marca que identificaria um mascarado."""
    fornecedores = identificar(registros, cadastro)
    for linha in linhas:
        numero = fornecedores.de_registro[linha["registro"]]
        publico = fornecedores.publicos[numero]
        linha["fornecedor_classe"] = publico["classe"]
        linha["fornecedor_documento"] = publico["documento"]
        linha["fornecedor_nome"] = publico["nome"]
        linha["marca_omitida"] = marca_identifica(linha["marca"], fornecedores.nomes_mascarados.get(numero),
                                                  fornecedores.guarda)
        if linha["marca_omitida"]:
            linha["marca"] = None
    return fornecedores


# ---------- lista de quem fornece ----------

def quem_fornece(linhas: list[dict], fornecedores: Fornecedores, limite: int = COM_NOME_NA_LISTA) -> dict:
    """Quem tem nome aparece com nome; os mascarados, numa linha por classe (decisão de 28/11/2026).

    Conta fornecedores distintos e a parcela dos preços de cada linha. `linhas` são as que entram nas
    estatísticas do grupo, então as parcelas somam o grupo inteiro. Quem passa de `limite` fornecedores
    com nome fica somado em `demais_com_nome`.
    """
    total = len(linhas)
    precos = Counter(fornecedores.de_registro[linha["registro"]] for linha in linhas)

    def soma(numeros) -> dict:
        quantos = sum(precos[numero] for numero in numeros)
        return {"fornecedores": len(numeros), "precos": quantos, "parcela": round(quantos / total, 4)}

    com_nome = sorted((n for n in precos if fornecedores.publicos[n]["classe"] == p.PESSOA_JURIDICA),
                      key=lambda n: (-precos[n], fornecedores.publicos[n]["documento"]))
    por_classe = defaultdict(list)
    for numero in precos:
        if fornecedores.publicos[numero]["classe"] != p.PESSOA_JURIDICA:
            por_classe[fornecedores.publicos[numero]["classe"]].append(numero)
    demais = com_nome[limite:]
    return {
        "fornecedores": len(precos), "precos": total,
        "com_nome": [{**{k: v for k, v in fornecedores.publicos[n].items() if k in ("nome", "documento")},
                      **({"ressalva": fornecedores.publicos[n]["ressalva"]} if fornecedores.publicos[n]["ressalva"] else {}),
                      "precos": precos[n], "parcela": round(precos[n] / total, 4)} for n in com_nome[:limite]],
        "demais_com_nome": soma(demais) if demais else None,
        "sem_nome": [{"classe": classe, **soma(por_classe[classe])} for classe in p.MASCARADOS if classe in por_classe],
    }
