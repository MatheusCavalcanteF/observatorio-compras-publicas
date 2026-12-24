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

Classe mantida de uma versão anterior chega já mascarada (`acervo.py`), sem o identificador de quem ficou
sem nome. A contagem de fornecedores distintos dela é a que a versão guardou, por código e unidade: não há
como refazê-la a partir das linhas. E `mascarar_mantidas` tira o nome de quem aparecia na versão anterior e
que a coleta nova mascara.
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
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

    def com(self, nomes_mascarados: Iterable[str] = (), documentos_mascarados: Iterable[tuple[str, str]] = (),
            nomes_exibidos: Iterable[str] = ()) -> Guarda:
        """Outra guarda, com tudo o que esta conhece e mais o que é dado."""
        outra = Guarda(nomes_mascarados, documentos_mascarados, nomes_exibidos)
        for meus, dela in ((self._mascarados, outra._mascarados), (self._exibidos, outra._exibidos)):
            for primeira, nomes in meus.por_primeira.items():
                dela.por_primeira[primeira] |= nomes
        outra._documentos |= self._documentos
        outra._raizes |= self._raizes
        return outra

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

    O número do fornecedor existe só na memória, para contar fornecedores distintos. `mascarados_por_raiz` tem
    a classe e os nomes de cada CNPJ básico mascarado, também só na memória.

    `distintos_mantidos` é das classes que vieram de uma versão anterior: por código e unidade, quantos
    fornecedores distintos há em cada classe sem nome. Os registros delas não estão em `de_registro`.
    """
    publicos: list[dict]
    de_registro: dict[int, int]
    nomes_mascarados: dict[int, frozenset[str]]
    guarda: Guarda
    mascarados_por_raiz: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
    distintos_mantidos: dict[tuple[int, str], dict[str, int]] = field(default_factory=dict)

    def distintos_sem_nome(self, linhas: list[dict]) -> dict[str, int]:
        """Quantos fornecedores distintos há em cada classe sem nome, nas linhas de um código numa unidade."""
        if linhas and linhas[0]["registro"] not in self.de_registro:
            return self.distintos_mantidos.get((linhas[0]["codigo"], linhas[0]["unidade"]), {})
        numeros = {self.de_registro[linha["registro"]] for linha in linhas}
        return Counter(self.publicos[n]["classe"] for n in numeros if self.publicos[n]["classe"] != p.PESSOA_JURIDICA)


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
    por_raiz = defaultdict(list)
    for numero, (_, dados) in enumerate(sorted(grupos.items())):
        if numero in nomes_mascarados and dados["forma"] in m16.FORMAS_DE_CNPJ:
            por_raiz[dados["documento"][:8]].append(numero)
    mascarados_por_raiz = {raiz: (m16._mais_mascarada({publicos[n]["classe"] for n in numeros}),
                                  frozenset().union(*(nomes_mascarados[n] for n in numeros))) for raiz, numeros in por_raiz.items()}
    return Fornecedores(publicos, de_registro, nomes_mascarados, guarda, mascarados_por_raiz)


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
        linha["fornecedor_ressalva"] = publico["ressalva"]
        linha["marca_omitida"] = marca_identifica(linha["marca"], fornecedores.nomes_mascarados.get(numero),
                                                  fornecedores.guarda)
        if linha["marca_omitida"]:
            linha["marca"] = None
    return fornecedores


def mascarar_mantidas(mantidas: list[dict], distintos: dict[tuple[int, str], dict[str, int]], novas: list[dict],
                      fornecedores: Fornecedores, comparavel: Callable[[dict], bool]) -> tuple[Fornecedores, dict]:
    """Aplica às linhas mantidas de uma versão anterior o que a coleta nova sabe de quem não pode ter nome.

    Um CNPJ exibido na versão anterior pode ser de uma pessoa só no cadastro usado agora. Se a coleta nova
    mascara algum CNPJ da mesma raiz, a linha mantida perde o nome e o documento e fica com a classe nova. Quem
    já estava sem nome continua sem nome. A guarda passa a conhecer também o nome e o CNPJ que a versão anterior
    mostrava, e a marca que identificaria um deles sai das linhas mantidas e das novas.

    Muda as linhas. Devolve os fornecedores das duas partes juntas e quantos perderam o nome. Cada um deles era
    contado à parte dos que já não tinham nome, então a contagem de distintos do grupo continua exata.
    """
    distintos = {grupo: dict(classes) for grupo, classes in distintos.items()}
    perderam: dict[str, set[str]] = defaultdict(set)  # documento: nomes que a versão anterior mostrava
    nomes_da_linha, por_grupo = {}, defaultdict(set)
    for linha in mantidas:
        documento = linha["fornecedor_documento"]
        if documento is None or documento[:8] not in fornecedores.mascarados_por_raiz:
            continue
        classe, nomes = fornecedores.mascarados_por_raiz[documento[:8]]
        perderam[documento].add(linha["fornecedor_nome"])
        nomes_da_linha[linha["registro"]] = nomes | {linha["fornecedor_nome"]}
        if comparavel(linha):
            por_grupo[(linha["codigo"], linha["unidade"])].add((documento, classe))
        linha.update(fornecedor_classe=classe, fornecedor_documento=None, fornecedor_nome=None, fornecedor_ressalva=None)
    for grupo, do_grupo in por_grupo.items():
        contagem = distintos.setdefault(grupo, {})
        for _, classe in do_grupo:
            contagem[classe] = contagem.get(classe, 0) + 1
    guarda = fornecedores.guarda.com(
        nomes_mascarados={nome for nomes in perderam.values() for nome in nomes},
        documentos_mascarados={(documento, m16.forma_do_identificador(documento)) for documento in perderam},
        nomes_exibidos={linha["fornecedor_nome"] for linha in mantidas if linha["fornecedor_nome"]})
    marcas = 0
    for linha in [*mantidas, *novas]:
        if marca_identifica(linha["marca"], nomes_da_linha.get(linha["registro"]), guarda):
            linha.update(marca=None, marca_omitida=True)
            marcas += 1
    return (replace(fornecedores, guarda=guarda, distintos_mantidos=distintos),
            {"fornecedores": len(perderam), "registros": len(nomes_da_linha), "marcas": marcas})


# ---------- lista de quem fornece ----------

def quem_fornece(linhas: list[dict], fornecedores: Fornecedores, limite: int = COM_NOME_NA_LISTA) -> dict:
    """Quem tem nome aparece com nome; os mascarados, numa linha por classe (decisão de 28/11/2026).

    Conta fornecedores distintos e a parcela dos preços de cada linha. `linhas` são as que entram nas
    estatísticas do grupo, então as parcelas somam o grupo inteiro. Quem passa de `limite` fornecedores
    com nome fica somado em `demais_com_nome`. Quem tem nome sai das próprias linhas; dos outros, só
    `fornecedores` sabe quantos são.
    """
    total = len(linhas)
    exibidas = [linha for linha in linhas if linha["fornecedor_classe"] == p.PESSOA_JURIDICA]
    linha_de = {linha["fornecedor_documento"]: linha for linha in exibidas}
    precos = Counter(linha["fornecedor_documento"] for linha in exibidas)
    precos_sem_nome = Counter(linha["fornecedor_classe"] for linha in linhas if linha["fornecedor_classe"] != p.PESSOA_JURIDICA)
    distintos = fornecedores.distintos_sem_nome(linhas)

    def soma(quantos: int, dos_precos: int) -> dict:
        return {"fornecedores": quantos, "precos": dos_precos, "parcela": round(dos_precos / total, 4)}

    def com_nome(documento: str) -> dict:
        nome, ressalva = linha_de[documento]["fornecedor_nome"], linha_de[documento]["fornecedor_ressalva"]
        return {"documento": documento, "nome": nome, **({"ressalva": ressalva} if ressalva else {}),
                "precos": precos[documento], "parcela": round(precos[documento] / total, 4)}

    em_ordem = sorted(precos, key=lambda documento: (-precos[documento], documento))
    demais = em_ordem[limite:]
    return {
        "fornecedores": len(precos) + sum(distintos.values()), "precos": total,
        "com_nome": [com_nome(documento) for documento in em_ordem[:limite]],
        "demais_com_nome": soma(len(demais), sum(precos[documento] for documento in demais)) if demais else None,
        "sem_nome": [{"classe": classe, **soma(distintos[classe], precos_sem_nome[classe])}
                     for classe in p.MASCARADOS if classe in precos_sem_nome],
    }
