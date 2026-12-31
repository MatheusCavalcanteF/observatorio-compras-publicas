"""Quem fornece: cruzamento com o cadastro do CNPJ, mascaramento e a lista por classe.

As regras são as de `investigacao/privacidade.py` e da medição 16, importadas de lá: cadastro
(natureza, opção pelo MEI, quadro de sócios), sinais de uma pessoa só no registro da compra e nome
exibido pela razão social do cadastro quando a compra traz mais de uma. Só pessoa jurídica
confirmada pelo cadastro sai com nome e CNPJ. Sem o cruzamento, ninguém sai com nome.

Duas proteções são deste módulo, porque só aparecem na montagem dos arquivos:

- filial: se um CNPJ é mascarado por ser de uma pessoa, os outros CNPJs com a mesma raiz também são;
- marca: o texto livre da marca às vezes traz o nome ou o documento do próprio fornecedor. Quando
  isso acontece com fornecedor mascarado, ou quando o texto tem 11 dígitos ou mais ou o CNPJ com letras
  de quem não aparece com nome, a marca é omitida. O mesmo vale para tudo o que a `Guarda` acusaria no
  arquivo pronto, que pararia a geração.

O identificador e a razão social de quem é mascarado ficam só na memória, na `Guarda`, que confere os
arquivos prontos. Nenhuma mensagem de erro deste módulo traz nome, CPF ou CNPJ.

Classe mantida de uma versão anterior chega já mascarada (`acervo.py`), sem o identificador de quem ficou
sem nome. A contagem de fornecedores distintos dela é a que a versão guardou, por código e unidade: não há
como refazê-la a partir das linhas. Quem tem nome nela passa de novo pelas regras, com o cadastro da rodada
(`reclassificar`), e `mascarar_mantidas` tira o nome de quem não pode mais aparecer.

Os pedidos de retirada (`retiradas.py`) valem depois das regras: só tiram nome, nunca põem.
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
from investigacao.documento import normalizar_documento
from observatorio.retiradas import NENHUMA, Retiradas

COM_NOME_NA_LISTA = 20
CLASSES_DE_PESSOA = (p.PESSOA_FISICA, p.MEI, p.UMA_PESSOA)
CLASSE_DOS_RETIRADOS = p.SEM_CONFIRMACAO  # uma classe própria apontaria quem fez o pedido (retiradas.py)
# Palavras que não identificam ninguém e por isso não ligam uma marca a uma razão social.
PALAVRAS_GENERICAS = m16.PALAVRAS_DE_EMPRESA | frozenset(
    "CIA DAS DOS EIRELI INDIVIDUAL LTDA SLU SOCIEDADE UNIPESSOAL".split())
MENOR_PALAVRA = 3
PORTE_OU_TIPO = frozenset("EIRELI EPP LTDA ME MEI SLU".split())

_ONZE_DIGITOS = re.compile(r"(?:[0-9][ ./-]?){10}[0-9]")
_DOCUMENTO = re.compile(r"[0-9A-Z][0-9A-Z./-]*[0-9A-Z]")
# Onze dígitos soltos ou no desenho do CPF, com qualquer separador, param a geração. A exceção é o fim do CNPJ de três letras e onze
# algarismos de quem aparece com nome (`Guarda._traz_cpf`).
_FORMA_DE_CPF = p.FORMA_DE_CPF
# O ponto de fim de frase e a palavra colada não escondem a raiz. Com mais algarismos de um dos lados, o número é outro.
_RAIZ_PONTUADA = re.compile(r"(?<![0-9])(?<![0-9]\.)[0-9A-Z]{2}\.[0-9A-Z]{3}\.[0-9A-Z]{3}(?!\.?[0-9])")
# Sem pontos, só a raiz que mistura letra e algarismo, sozinha ou no começo de um CNPJ. A de oito algarismos é também um número
# de registro, e a de oito letras pode ser uma palavra comum.
_RAIZ_MISTA = re.compile(r"(?<![0-9A-Z])(?=[A-Z]{0,7}[0-9])(?=[0-9]{0,7}[A-Z])([0-9A-Z]{8})(?:[0-9A-Z]{4}[0-9]{2})?(?![0-9A-Z])")
_CNPJ_NO_TEXTO = re.compile(r"(?<![0-9A-Z])([0-9A-Z]{2})\.?([0-9A-Z]{3})\.?([0-9A-Z]{3})/?[0-9A-Z]{4}-?[0-9]{2}(?![0-9A-Z])")


class CruzamentoIncompleto(RuntimeError):
    """O cadastro local não cobre os fornecedores dos registros."""


# ---------- cadastro ----------

def _sem_razao_social(basicos: frozenset[str]) -> dict[str, frozenset[str]]:
    return {}


@dataclass(frozen=True)
class CadastroDoMes:
    """O que o cruzamento sabe de cada CNPJ básico.

    `ler_razoes_sociais` só é chamada para quem a regra exibe, para quem a versão anterior exibia e para quem pediu a
    retirada, que a guarda precisa reconhecer. Devolve todas as razões sociais de cada um: quem está repetido em Empresas
    pode ter mais de uma, nunca aparece com nome e nenhuma delas pode sair.
    """
    mes: str | None = None
    natureza: dict = field(default_factory=dict)
    opcao_mei: dict = field(default_factory=dict)
    socios: dict = field(default_factory=dict)
    repetidos: frozenset = frozenset()
    ler_razoes_sociais: Callable[[frozenset[str]], dict[str, frozenset[str]]] = _sem_razao_social

    def lendo_junto(self, basicos: frozenset[str]) -> CadastroDoMes:
        """O mesmo cadastro, em que a primeira leitura de razões sociais já inclui `basicos` e o que foi lido fica na
        memória. Cada leitura percorre os 10 arquivos de Empresas."""
        lidas, procurados = {}, set()

        def ler(pedidos: frozenset[str]) -> dict[str, frozenset[str]]:
            if faltam := (pedidos | basicos) - procurados:
                lidas.update(self.ler_razoes_sociais(frozenset(faltam)))
                procurados.update(faltam)
            return {basico: lidas[basico] for basico in pedidos if basico in lidas}
        return replace(self, ler_razoes_sociais=ler)


SEM_CADASTRO = CadastroDoMes()  # nenhum CNPJ confirmado: todos ficam mascarados


def _razoes_sociais_em_disco(manifesto: dict, pasta: Path | None = None) -> Callable[[frozenset[str]], dict[str, frozenset[str]]]:
    """Leitor das razões sociais em Empresas, na pasta do mês da investigação ou em `pasta`. O texto fica só na memória."""
    def ler(basicos: frozenset[str]) -> dict[str, frozenset[str]]:
        do_cadastro: dict[str, set[str]] = defaultdict(set)
        for registro in m15._arquivos_do_grupo(manifesto, "Empresas"):
            repetidas: dict[str, set[str]] = {}
            parte = m15.ler_conferido(m15._caminho_do_registro(registro, pasta), registro["sha256"],
                                      lambda blocos: razoes_sociais(blocos, basicos, nome=registro["nome"], repetidas=repetidas))
            for basico, nome in parte.items():
                do_cadastro[basico] |= {nome, *repetidas.get(basico, ())} - {""}
        return {basico: frozenset(nomes) for basico, nomes in do_cadastro.items()}
    return ler


def cadastro_local(registros: dict[int, dict], mantidos: frozenset[str] = frozenset()) -> CadastroDoMes:
    """O cadastro do mês já em disco: os intermediários da medição 16 e os arquivos de Empresas.

    Nada é baixado. Se algum fornecedor dos registros, ou algum CNPJ básico de `mantidos`, não passou pelo
    cruzamento, a leitura para.
    """
    conferencia = m15._ler_json(m16.CONFERENCIA, "conferir da medição 16")
    leitura = m15._ler_json(m16.SOCIOS, "socios da medição 16")
    manifesto = m15._ler_json(m15.MANIFESTO, "baixar da medição 15")
    basicos = m16.interesse(m16.agrupar_fornecedores(registros)) | mantidos
    if not basicos <= set(conferencia["interesse"]) or not basicos <= set(leitura["interesse"]):
        raise CruzamentoIncompleto("Há fornecedor que não passou pelo cruzamento: rode 'conferir' e 'socios' da medição 16 ou use "
                                   "--cnpj com uma pasta de observatorio.cnpj")
    return CadastroDoMes(mes=m15.MES, natureza=conferencia["natureza"], opcao_mei=conferencia["opcao_mei"],
                         socios=leitura["contagem"], repetidos=frozenset(conferencia["basicos_repetidos_em_empresas"]),
                         ler_razoes_sociais=_razoes_sociais_em_disco(manifesto))


def cadastro_do_mes(pasta_cnpj: Path, registros: dict[int, dict], coleta: Path | None = None,
                    mantidos: frozenset[str] = frozenset(), base: Path | None = None) -> CadastroDoMes:
    """O cadastro de uma pasta mensal preparada por `cnpj.py`, para qualquer carga. Não usa a rede.

    `mantidos` são os CNPJs básicos com nome nas classes mantidas de uma versão anterior. `coleta` e `base` são as
    pastas de onde vieram uns e outros, e só entram no comando que a mensagem de erro sugere.
    """
    from observatorio import cnpj  # aqui dentro porque cnpj.py importa este módulo
    return cnpj.carregar_cadastro(pasta_cnpj, registros, coleta, mantidos, base)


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


def _sem_documento(nome: str) -> list[str]:
    """As palavras do nome sem o CPF e sem o CNPJ do começo. Com CPF, o nome é o de uma pessoa, e sai também o "ME" ou "LTDA" do fim."""
    palavras = _sem_digitos_nas_pontas(_palavras(p.nome_sem_documento(nome)))
    if p.CPF_NO_NOME.search(nome):
        while palavras and palavras[-1] in PORTE_OU_TIPO:
            palavras.pop()
    return palavras


class _Nomes:
    """Procura uma lista de nomes num texto, por palavras inteiras, sem acento, pontuação e caixa.

    Nome de uma palavra só vale quando é o texto inteiro: no meio de uma descrição, "comercial" é só
    uma palavra. Com `sem_digitos_nas_pontas=True`, também guarda o nome sem algarismos no início ou
    no fim (padrão de MEI e empresário individual) e sem o CPF ou o CNPJ que vier nele, para que o nome
    sozinho não passe pela guarda.

    Os nomes de duas palavras ou mais ficam numa árvore: cada nó leva da palavra seguinte ao próximo nó, e `_FIM` marca
    onde um nome acaba. A busca anda uma vez pelo texto, sem comparar com cada nome que começa pela mesma palavra.
    """

    _FIM = ""  # nenhuma palavra é vazia

    def __init__(self, nomes=(), sem_digitos_nas_pontas: bool = False):
        self.unicos: set[str] = set()
        self.arvore: dict[str, dict] = {}
        for nome in nomes:
            base = _palavras(nome)
            variantes = [base]
            if sem_digitos_nas_pontas:
                variantes += [_sem_digitos_nas_pontas(base), _sem_documento(nome)]
            for palavras in variantes:
                if len("".join(palavras)) < m16.TAMANHO_MINIMO_PARA_VARRER:
                    continue
                if len(palavras) == 1:
                    self.unicos.add(palavras[0])
                    continue
                no = self.arvore
                for palavra in palavras:
                    no = no.setdefault(palavra, {})
                no[self._FIM] = {}

    def __bool__(self) -> bool:
        return bool(self.unicos or self.arvore)

    def unir(self, outros: _Nomes) -> _Nomes:
        """Outra lista, com os nomes das duas. Os nós são copiados: nenhuma das duas muda nem divide um nó com a nova."""
        juntos = _Nomes()
        juntos.unicos = self.unicos | outros.unicos
        a_copiar = [(self.arvore, juntos.arvore), (outros.arvore, juntos.arvore)]
        while a_copiar:
            de, para = a_copiar.pop()
            for palavra, no in de.items():
                a_copiar.append((no, para.setdefault(palavra, {})))
        return juntos

    def tamanho_em(self, palavras: list[str], inicio: int) -> int:
        """Quantas palavras tem o nome mais longo que começa em `inicio`; 0 se nenhum."""
        if len(palavras) == 1:
            return int(palavras[inicio] in self.unicos)
        no, tamanho = self.arvore, 0
        for posicao in range(inicio, len(palavras)):
            no = no.get(palavras[posicao])
            if no is None:
                break
            if self._FIM in no:
                tamanho = posicao - inicio + 1
        return tamanho


def _aponta_alguem(documento: str) -> bool:
    """O documento normalizado serve para achar um fornecedor num texto. Não servem o marcador fixo da fonte, o que é curto
    demais e o que está todo encoberto por asteriscos."""
    return (documento not in m16.MARCADORES and len(documento) >= m16.TAMANHO_MINIMO_PARA_VARRER
            and any(caractere.isalnum() for caractere in documento))


class Guarda:
    """Nomes e documentos dos fornecedores mascarados, para conferir marcas e arquivos prontos.

    `raizes_retiradas` são as dos pedidos de retirada: nenhum CNPJ que comece por uma delas pode aparecer, mesmo de
    uma filial que não está na carga.

    `filiais_sem_nome` são os CNPJs mascarados só porque a compra não trouxe a razão social. O CNPJ completo deles não
    pode sair; a raiz é a da empresa e só é segredo enquanto nenhuma filial dela aparece com nome (`raizes_exibidas`).
    Quem monta a guarda aplica o mesmo aos nomes (`_segredos_da_filial`).

    `nomes_exibidos` são os dos fornecedores que aparecem e os dos órgãos compradores, que são públicos: há escola com o nome de
    uma pessoa que também é o de um fornecedor.

    O documento que a fonte já entrega com asteriscos fica à parte (`_com_asteriscos`): o asterisco faz parte dele, e nos outros
    é só o que está em volta.
    """

    def __init__(self, nomes_mascarados=(), documentos_mascarados=(), nomes_exibidos=(), raizes_retiradas=(),
                 filiais_sem_nome=(), raizes_exibidas=()):
        self._mascarados = _Nomes(nomes_mascarados, sem_digitos_nas_pontas=True)
        self._exibidos = _Nomes(nomes_exibidos)
        self._retiradas = set(raizes_retiradas)
        self._documentos, self._raizes, self._com_asteriscos = set(filiais_sem_nome), set(raizes_retiradas), set()
        self._raizes_das_filiais, self._raizes_exibidas = {documento[:8] for documento in filiais_sem_nome}, set(raizes_exibidas)
        for documento, forma in documentos_mascarados:
            if not _aponta_alguem(documento):
                continue
            (self._com_asteriscos if "*" in documento else self._documentos).add(documento)
            if forma in m16.FORMAS_DE_CNPJ:
                self._raizes.add(documento[:8])

    def com(self, nomes_mascarados: Iterable[str] = (), documentos_mascarados: Iterable[tuple[str, str]] = (),
            nomes_exibidos: Iterable[str] = (), filiais_sem_nome: Iterable[str] = (),
            raizes_exibidas: Iterable[str] = ()) -> Guarda:
        """Outra guarda, com tudo o que esta conhece e mais o que é dado."""
        outra = Guarda(nomes_mascarados, documentos_mascarados, nomes_exibidos, filiais_sem_nome=set(filiais_sem_nome),
                       raizes_exibidas=raizes_exibidas)
        outra._mascarados = self._mascarados.unir(outra._mascarados)
        outra._exibidos = self._exibidos.unir(outra._exibidos)
        outra._documentos |= self._documentos
        outra._com_asteriscos |= self._com_asteriscos
        outra._raizes |= self._raizes
        outra._retiradas |= self._retiradas
        outra._raizes_das_filiais |= self._raizes_das_filiais
        outra._raizes_exibidas |= self._raizes_exibidas
        return outra

    def _raiz_secreta(self, raiz: str) -> bool:
        return raiz in self._raizes or (raiz in self._raizes_das_filiais and raiz not in self._raizes_exibidas)

    def traz_cnpj_de_fora(self, texto: str) -> bool:
        """O texto traz o CNPJ de uma empresa que não aparece com nome na carga."""
        return any(p.cnpj_em_texto(achado[0]) and "".join(achado.groups()) not in self._raizes_exibidas
                   for achado in _CNPJ_NO_TEXTO.finditer(texto.upper()))

    def _cnpj_publico(self, achado: re.Match) -> bool:
        """O trecho achado por `_CNPJ_NO_TEXTO` é um CNPJ válido, de empresa que aparece com nome e que não está em segredo."""
        raiz, documento = "".join(achado.groups()), normalizar_documento(achado[0])
        return (raiz in self._raizes_exibidas and p.cnpj_em_texto(documento) and raiz not in self._retiradas
                and documento not in self._documentos and not self._raiz_secreta(raiz))

    def _traz_cpf(self, maiusculo: str) -> bool:
        """Há algo com a forma de CPF fora dos CNPJs públicos. O CNPJ de três letras e onze algarismos termina com a forma de um."""
        achados = list(_FORMA_DE_CPF.finditer(maiusculo))
        publicos = [cnpj.span() for cnpj in _CNPJ_NO_TEXTO.finditer(maiusculo) if self._cnpj_publico(cnpj)] if achados else []
        return any(not any(inicio <= achado.start() and achado.end() <= fim for inicio, fim in publicos) for achado in achados)

    def traz_nome(self, texto: str) -> bool:
        """Algum nome mascarado aparece inteiro no texto."""
        palavras = _palavras(texto)
        return any(self._mascarados.tamanho_em(palavras, i) for i in range(len(palavras)))

    def achado(self, texto: str) -> str | None:
        """O que vazou num texto pronto ("nome", "documento" ou "raiz de CNPJ"), ou None.

        Um nome mascarado que está inteiro dentro do nome de um fornecedor exibido ou de um órgão comprador não
        conta: o texto ali é o nome de quem pode aparecer. Se passa do fim dele, conta.

        Só é procurado o que pode estar ali: CPF, CNPJ e raiz sem pontos têm sempre algarismo, e o que a guarda não conhece não
        aparece. O documento de outra forma e a raiz com pontos podem ser só de letras e não dependem de haver algarismo.
        """
        maiusculo = texto.upper()
        tem_digito, tem_raizes = any(caractere.isdigit() for caractere in maiusculo), bool(self._raizes or self._raizes_das_filiais)
        if tem_digito and self._traz_cpf(maiusculo):
            return "documento"
        if self._documentos and any(re.sub(r"[./-]", "", trecho) in self._documentos for trecho in _DOCUMENTO.findall(maiusculo)):
            return "documento"
        if self._com_asteriscos and "*" in maiusculo:
            sem_pontuacao = normalizar_documento(maiusculo)
            if any(documento in sem_pontuacao for documento in self._com_asteriscos):
                return "documento"
        if self._retiradas and tem_digito and any("".join(raiz) in self._retiradas for raiz in _CNPJ_NO_TEXTO.findall(maiusculo)):
            return "documento"
        if tem_raizes and "." in maiusculo \
                and any(self._raiz_secreta(raiz.replace(".", "")) for raiz in _RAIZ_PONTUADA.findall(maiusculo)):
            return "raiz de CNPJ"
        if tem_raizes and tem_digito and any(self._raiz_secreta(raiz) for raiz in _RAIZ_MISTA.findall(maiusculo)):
            return "raiz de CNPJ"
        return "nome" if self._mascarados and self._traz_nome_fora_dos_exibidos(_palavras(texto)) else None

    def _traz_nome_fora_dos_exibidos(self, palavras: list[str]) -> bool:
        """Algum nome mascarado passa do fim de todos os exibidos que começam nele ou antes. Os exibidos só são procurados
        quando há um mascarado a cobrir, e cada posição uma vez só."""
        exibido_ate = fim_do_exibido = 0  # os exibidos que começam antes de `exibido_ate` já estão em `fim_do_exibido`
        for i in range(len(palavras)):
            tamanho = self._mascarados.tamanho_em(palavras, i)
            if not tamanho or i + tamanho <= fim_do_exibido:
                continue
            for k in range(exibido_ate, i + 1):
                fim_do_exibido = max(fim_do_exibido, k + self._exibidos.tamanho_em(palavras, k))
            exibido_ate = i + 1
            if i + tamanho > fim_do_exibido:
                return True
        return False


# ---------- classe e nome de cada fornecedor ----------

@dataclass(frozen=True)
class Fornecedores:
    """`publicos[i]` é o que pode sair sobre o fornecedor i; `de_registro` diz qual é o de cada registro.

    O número do fornecedor existe só na memória, para contar fornecedores distintos. `mascarados_por_raiz` tem
    a classe e os nomes de cada CNPJ básico mascarado, também só na memória. `filiais_sem_nome` tem o mesmo, por CNPJ
    completo, de quem ficou sem nome só porque a compra não trouxe a razão social: isso não diz nada das outras filiais.

    `distintos_mantidos` é das classes que vieram de uma versão anterior: por código e unidade, quantos
    fornecedores distintos há em cada classe sem nome. Os registros delas não estão em `de_registro`.
    """
    publicos: list[dict]
    de_registro: dict[int, int]
    nomes_mascarados: dict[int, frozenset[str]]
    guarda: Guarda
    mascarados_por_raiz: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
    filiais_sem_nome: dict[str, tuple[str, frozenset[str]]] = field(default_factory=dict)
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


def _classificar(grupos: dict, registros: dict[int, dict], cadastro: CadastroDoMes) -> tuple[dict, dict, set]:
    """Classe final de cada fornecedor, a razão social do cadastro dos que passaram pela regra do nome e quais deles
    ficaram sem confirmação só porque nenhum registro da compra traz a razão social."""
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
    razoes = cadastro.ler_razoes_sociais(basicos) if basicos else {}
    if any(len(nomes) > 1 for nomes in razoes.values()):
        raise CruzamentoIncompleto("Um CNPJ básico que teria nome tem mais de uma razão social em Empresas, e o cruzamento não o marcou "
                                   "como repetido: refaça o cruzamento")
    do_cadastro = {basico: nome for basico, nomes in razoes.items() for nome in nomes}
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
    return classe_de, do_cadastro, {chave for chave in visiveis if classe_de[chave] == p.SEM_CONFIRMACAO}


def _segredos_da_filial(proprios: Iterable[str], da_empresa: Iterable[str], exibida: bool, exibidos: set[str]) -> set[str]:
    """Os nomes que não podem sair por causa de uma filial sem razão social na compra. Se outra filial aparece com nome, a
    razão social da empresa é pública, e só continua em segredo o nome que era desta e não está em lugar nenhum."""
    return set(proprios) - exibidos if exibida else {*proprios, *da_empresa}


def _sem_nome(classe: str) -> dict:
    return {"classe": classe, "documento": None, "nome": None, "ressalva": None}


def identificar(registros: dict[int, dict], cadastro: CadastroDoMes = SEM_CADASTRO, retiradas: Retiradas = NENHUMA) -> Fornecedores:
    """Classe, nome e CNPJ que podem sair, por fornecedor distinto.

    Fornecedor distinto é cada CNPJ (filial tem o seu) ou CPF. Onde o identificador não aponta um
    fornecedor só, como a palavra ESTRANGEIRO ou o documento ausente, cada registro conta como um.

    Quem pediu a retirada pelo CNPJ e teria nome fica em CLASSE_DOS_RETIRADOS. O registro retirado sozinho conta
    como um fornecedor à parte: ligá-lo aos outros do mesmo fornecedor diria de quem ele é.

    A filial sem razão social na compra fica sem nome, e as outras da empresa seguem a regra delas. Na linha da que ficou
    sem nome, a marca é conferida com a razão social de todas.
    """
    grupos = m16.agrupar_fornecedores(registros)
    classe_de, do_cadastro, sem_razao_social = _classificar(grupos, registros, cadastro)
    dos_retirados = cadastro.ler_razoes_sociais(retiradas.raizes) if retiradas.raizes else {}
    publicos, de_registro, nomes_mascarados, por_raiz, filiais = [], {}, {}, defaultdict(list), {}
    documentos_mascarados, nomes_da_empresa, segredos = set(), defaultdict(set), set()
    for dados in grupos.values():
        if dados["forma"] in m16.FORMAS_DE_CNPJ:
            nomes_da_empresa[dados["documento"][:8]] |= dados["nomes"]
    for chave, dados in sorted(grupos.items()):
        raiz = dados["documento"][:8] if dados["forma"] in m16.FORMAS_DE_CNPJ else None
        classe = CLASSE_DOS_RETIRADOS if classe_de[chave] == p.PESSOA_JURIDICA and raiz in retiradas.raizes else classe_de[chave]
        na_base = do_cadastro.get(raiz)
        if classe == p.PESSOA_JURIDICA:
            for registro in retiradas.registros.intersection(dados["registros"]):
                de_registro[registro] = len(publicos)
                publicos.append(_sem_nome(CLASSE_DOS_RETIRADOS))
        dele = [registro for registro in dados["registros"] if registro not in de_registro]
        if not dele:
            continue
        # O nome sai só dos registros que ficam. Se nenhum deles traz razão social, vale a do cadastro; sem ela, ninguém
        # confirma quem é, como na compra em que todos os registros vêm sem razão social.
        da_compra = [(registros[r].get("dataCompra"), registros[r]["nomeFornecedor"]) for r in dele
                     if str(registros[r].get("nomeFornecedor") or "").strip()]
        so_a_filial = chave in sem_razao_social
        if classe == p.PESSOA_JURIDICA and not (da_compra or na_base):
            classe, so_a_filial = p.SEM_CONFIRMACAO, True
        numero, publico = len(publicos), _sem_nome(classe)
        if classe == p.PESSOA_JURIDICA:
            nome, ressalva = p.nome_para_exibir(da_compra or [(None, na_base)], na_base)
            if nome is None:
                raise CruzamentoIncompleto("A regra do nome mascararia um fornecedor que a classe exibe")
            publico.update(documento=dados["documento"], nome=" ".join(nome.split()), ressalva=ressalva)
        else:
            outros_nomes = nomes_da_empresa[raiz] if so_a_filial else dos_retirados.get(raiz, frozenset())
            nomes_mascarados[numero] = frozenset(nome for nome in dados["nomes"] | {na_base} | outros_nomes if nome)
            if so_a_filial:
                filiais[dados["documento"]] = (classe, nomes_mascarados[numero])
            else:
                segredos |= nomes_mascarados[numero]
                documentos_mascarados.add((dados["documento"], dados["forma"]))
                if raiz:
                    por_raiz[raiz].append(numero)
        publicos.append(publico)
        de_registro.update((registro, numero) for registro in dele)
    mascarados_por_raiz = {raiz: (m16._mais_mascarada({publicos[n]["classe"] for n in numeros}),
                                  frozenset().union(*(nomes_mascarados[n] for n in numeros))) for raiz, numeros in por_raiz.items()}
    for raiz in retiradas.raizes.difference(mascarados_por_raiz):  # não vendeu nada nesta coleta, mas pode estar na versão anterior
        mascarados_por_raiz[raiz] = (CLASSE_DOS_RETIRADOS, dos_retirados.get(raiz, frozenset()))
    raizes_exibidas = {publico["documento"][:8] for publico in publicos if publico["documento"]}
    nomes_exibidos = {publico["nome"] for publico in publicos if publico["nome"]}
    segredos |= {nome for _, nomes in mascarados_por_raiz.values() for nome in nomes}
    for documento, (_, nomes) in filiais.items():
        segredos |= _segredos_da_filial(grupos[documento]["nomes"], nomes, documento[:8] in raizes_exibidas, nomes_exibidos)
    orgaos = {str(registro.get("nomeUasg") or "") for registro in registros.values()}
    guarda = Guarda(segredos, documentos_mascarados, nomes_exibidos | orgaos, retiradas.raizes, filiais, raizes_exibidas)
    return Fornecedores(publicos, de_registro, nomes_mascarados, guarda, mascarados_por_raiz, filiais)


def _traz_o_documento(marca: str, documento) -> bool:
    """A marca traz o documento do próprio fornecedor ou, se for um CNPJ, só a raiz dele, com qualquer pontuação."""
    procurado = normalizar_documento(documento)
    if m16.forma_do_identificador(procurado) in m16.FORMAS_DE_CNPJ:
        procurado = procurado[:8]
    return _aponta_alguem(procurado) and procurado in normalizar_documento(marca)


def marca_identifica(marca: str | None, nomes_do_fornecedor: frozenset[str] | None, guarda: Guarda, documento: str | None = None) -> bool:
    """A marca pode identificar um fornecedor mascarado.

    Vale para 11 dígitos ou mais (CPF, CNPJ), para o CNPJ com letras de quem não aparece com nome na
    carga, para o nome inteiro de qualquer mascarado, para o que a guarda acusaria no arquivo pronto
    e, no registro de um mascarado, para o `documento` dele, para a raiz do CNPJ dele e para uma
    palavra em comum com a razão social. A raiz sem pontos só com algarismos vale só ali: em outro
    registro é também um número qualquer. O custo é omitir também marcas legítimas, como a do
    fabricante que vende direto.

    O CNPJ só de algarismos sai até quando é o de quem aparece com nome, porque 11 dígitos ou mais
    podem ser um CPF. O CNPJ com letras de quem aparece continua, a não ser que traga 11 dígitos seguidos.
    """
    if not marca:
        return False
    if _ONZE_DIGITOS.search(marca) or guarda.traz_nome(marca) or guarda.achado(marca) or guarda.traz_cnpj_de_fora(marca) \
            or _traz_o_documento(marca, documento):
        return True
    if nomes_do_fornecedor is None:
        return False
    do_nome = {palavra for nome in nomes_do_fornecedor for palavra in _palavras(nome)
               if len(palavra) >= MENOR_PALAVRA} - PALAVRAS_GENERICAS
    return bool(do_nome & set(_palavras(marca)))


def aplicar(linhas: list[dict], registros: dict[int, dict], cadastro: CadastroDoMes = SEM_CADASTRO,
            retiradas: Retiradas = NENHUMA) -> Fornecedores:
    """Preenche as colunas de fornecedor e omite a marca que identificaria um mascarado. Do registro retirado, sai qualquer marca."""
    fornecedores = identificar(registros, cadastro, retiradas)
    for linha in linhas:
        numero = fornecedores.de_registro[linha["registro"]]
        publico = fornecedores.publicos[numero]
        linha["fornecedor_classe"] = publico["classe"]
        linha["fornecedor_documento"] = publico["documento"]
        linha["fornecedor_nome"] = publico["nome"]
        linha["fornecedor_ressalva"] = publico["ressalva"]
        documento = None if publico["documento"] else registros[linha["registro"]].get("niFornecedor")
        linha["marca_omitida"] = marca_identifica(linha["marca"], fornecedores.nomes_mascarados.get(numero), fornecedores.guarda, documento) \
            or (bool(linha["marca"]) and linha["registro"] in retiradas.registros)
        if linha["marca_omitida"]:
            linha["marca"] = None
    return fornecedores


def basicos_com_nome(linhas: Iterable[dict]) -> frozenset[str]:
    """CNPJs básicos dos fornecedores que têm nome nas linhas."""
    return frozenset(linha["fornecedor_documento"][:8] for linha in linhas if linha["fornecedor_documento"])


def reclassificar(mantidas: list[dict], cadastro: CadastroDoMes) -> dict[str, tuple[str, frozenset[str]]]:
    """Quem tem nome nas linhas mantidas e não pode mais aparecer pelo cadastro da rodada: por CNPJ básico, a classe
    e os nomes que o cadastro traz.

    São as regras da coleta nova, aplicadas ao CNPJ e à razão social que a versão anterior mostrava. Só respondem se
    o nome continua: a razão social de quem continua é a que já estava na linha, porque ela veio daquela compra.
    """
    registros = {linha["registro"]: {"niFornecedor": linha["fornecedor_documento"], "nomeFornecedor": linha["fornecedor_nome"],
                                     "dataCompra": linha["data"]} for linha in mantidas if linha["fornecedor_documento"]}
    if not registros:
        return {}
    grupos = m16.agrupar_fornecedores(registros)
    classe_de, _, _ = _classificar(grupos, registros, cadastro)
    por_raiz = defaultdict(set)
    for chave, dados in grupos.items():
        if classe_de[chave] != p.PESSOA_JURIDICA:
            por_raiz[dados["documento"][:8]].add(classe_de[chave])
    do_cadastro = cadastro.ler_razoes_sociais(frozenset(por_raiz)) if por_raiz else {}
    return {raiz: (m16._mais_mascarada(classes), do_cadastro.get(raiz, frozenset())) for raiz, classes in por_raiz.items()}


def mascarar_mantidas(mantidas: list[dict], distintos: dict[tuple[int, str], dict[str, int]], novas: list[dict],
                      fornecedores: Fornecedores, comparavel: Callable[[dict], bool],
                      reclassificados: dict[str, tuple[str, frozenset[str]]] | None = None,
                      registros_retirados: frozenset[int] = frozenset()) -> tuple[Fornecedores, dict]:
    """Tira das linhas mantidas de uma versão anterior o nome de quem não pode mais aparecer.

    São três motivos: a coleta nova mascara a empresa ou aquele CNPJ, o cadastro da rodada não o exibe mais
    (`reclassificados`) ou houve pedido de retirada, pelo CNPJ ou pelo registro. A linha perde o nome e o documento e
    fica com a classe nova. Quem já estava sem nome continua sem nome. A guarda passa a conhecer também o nome e o
    CNPJ que a versão anterior mostrava, e a marca que identificaria um deles sai das linhas mantidas e das novas.

    Muda as linhas. Devolve os fornecedores das duas partes juntas e quantos perderam o nome. Cada um deles era
    contado à parte dos que já não tinham nome, então a contagem de distintos do grupo continua exata. O registro
    retirado sozinho conta como um fornecedor, como na coleta nova.
    """
    por_raiz = dict(fornecedores.mascarados_por_raiz)
    for raiz, (classe, nomes) in (reclassificados or {}).items():
        outra, mais_nomes = por_raiz.get(raiz, (classe, frozenset()))
        por_raiz[raiz] = (m16._mais_mascarada({classe, outra}), nomes | mais_nomes)
    distintos = {grupo: dict(classes) for grupo, classes in distintos.items()}
    perderam: dict[str, set[str]] = defaultdict(set)  # documento: nomes que a versão anterior mostrava
    nomes_da_linha, documento_da_linha, por_grupo, mudaram = {}, {}, defaultdict(set), 0
    for linha in mantidas:
        documento, registro = linha["fornecedor_documento"], linha["registro"]
        mascara = documento and (por_raiz.get(documento[:8]) or fornecedores.filiais_sem_nome.get(documento))
        if not mascara and (documento is None or registro not in registros_retirados):
            continue
        if mascara:
            classe, nomes = mascara
            perderam[documento].add(linha["fornecedor_nome"])
            nomes_da_linha[registro], documento_da_linha[registro] = nomes | {linha["fornecedor_nome"]}, documento
            quem = documento
        else:
            classe, quem = CLASSE_DOS_RETIRADOS, registro
        if comparavel(linha):
            por_grupo[(linha["codigo"], linha["unidade"])].add((quem, classe))
        linha.update(fornecedor_classe=classe, fornecedor_documento=None, fornecedor_nome=None, fornecedor_ressalva=None)
        mudaram += 1
    for grupo, do_grupo in por_grupo.items():
        contagem = distintos.setdefault(grupo, {})
        for _, classe in do_grupo:
            contagem[classe] = contagem.get(classe, 0) + 1
    exibidas = basicos_com_nome([*mantidas, *novas])
    nomes_exibidos = {linha["fornecedor_nome"] for linha in [*mantidas, *novas] if linha["fornecedor_nome"]}
    documentos, filiais, segredos = set(), set(), set()
    for documento, proprios in perderam.items():
        if documento[:8] in por_raiz:
            documentos.add((documento, m16.forma_do_identificador(documento)))
            segredos |= proprios | por_raiz[documento[:8]][1]
        else:
            filiais.add(documento)
            segredos |= _segredos_da_filial(proprios, fornecedores.filiais_sem_nome[documento][1], documento[:8] in exibidas,
                                            nomes_exibidos)
    orgaos = {linha["nome_da_unidade_compradora"] or "" for linha in mantidas}  # os da coleta nova a guarda já conhece
    guarda = fornecedores.guarda.com(segredos, documentos, nomes_exibidos | orgaos, filiais, exibidas)
    marcas = 0
    for linha in [*mantidas, *novas]:
        if marca_identifica(linha["marca"], nomes_da_linha.get(linha["registro"]), guarda, documento_da_linha.get(linha["registro"])) \
                or (linha["marca"] and linha["registro"] in registros_retirados):
            linha.update(marca=None, marca_omitida=True)
            marcas += 1
    return (replace(fornecedores, guarda=guarda, distintos_mantidos=distintos),
            {"fornecedores": len(perderam), "registros": mudaram, "marcas": marcas})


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
