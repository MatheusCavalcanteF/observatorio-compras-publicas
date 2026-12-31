"""Sanções a empresas nos cadastros CEIS e CNEP, da CGU, e o cruzamento com as compras. Só biblioteca padrão, sem rede.

Nenhuma página do site usa este módulo ainda. A medição 21 mostra de onde vêm os arquivos e o que eles permitem dizer.

Os arquivos
-----------
O Portal da Transparência publica por dia um zip de cada cadastro, com um CSV de uma linha por sanção:

- CEIS: empresas e pessoas impedidas de licitar ou contratar, suspensas ou declaradas inidôneas;
- CNEP: punições da Lei Anticorrupção a empresas, quase todas multa e publicação da decisão.

O arquivo é uma fotografia do dia, não um histórico. Sanção que terminou sai dele: quase não há linha com data final no passado. Não
achar nada para uma compra antiga, portanto, não quer dizer que não havia sanção na época.

Privacidade
-----------
Os dois arquivos trazem CPF e nome de pessoa física, sem máscara. `ler_sancoes` descarta essa linha antes de ler o resto dela. Também
descarta a linha sem CNPJ válido e a de firma individual, em que a razão social começa pelo CNPJ ou pela raiz dele ou traz um CPF. Do que fica,
nenhum nome é guardado: nem o do sancionado, nem o número do processo, nem as observações, que às vezes trazem CPF.

O que fica ainda pode ser o CNPJ de uma pessoa só, porque os arquivos não dizem a natureza jurídica. Por isso a série não é publicável:
ela só pode ficar em `dados/` ou fora de qualquer repositório, e só sai daqui o que passa por `cruzar_sancoes`. Ele aceita apenas o registro
que `fornecedores.py` já liberou como pessoa jurídica, com o cadastro da Receita. Os outros são contados e mais nada, mesmo que o CNPJ
esteja num dos cadastros.

O que o cruzamento diz
----------------------
Que a empresa tem uma sanção registrada, com o tipo, a abrangência, o órgão e as datas da fonte, e onde a data da compra cai:

- `vigente_na_compra`: entre o início e o fim, contando os dois dias;
- `anterior_a_compra`: a sanção já tinha terminado;
- `posterior_a_compra`: a sanção ainda não tinha começado, tenha ou não data final;
- `sem_data_fim`: já tinha começado, e a fonte não diz quando termina. Não é o mesmo que vigente: multa não tem duração, e há sanção
  "com prazo determinado" sem a data;
- `sem_data_da_compra`: a compra não informa a data.

Não diz se a compra podia ou não ser feita. A abrangência pode não alcançar o órgão que comprou, a sanção pode ter sido suspensa pela
Justiça e o contrato pode ser anterior a ela. RESSALVA acompanha qualquer uso.

O casamento é pelo CNPJ completo. A sanção de outra filial da mesma empresa não é ligada à compra.

As mensagens de erro dizem a linha e o campo, nunca o conteúdo.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import zipfile
import zlib
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import NamedTuple

from investigacao.comum import em_pasta_versionada
from investigacao.documento import cnpj_valido, normalizar_documento, tem_formato_de_cpf
from investigacao.privacidade import FORMA_DE_CPF, PESSOA_JURIDICA, sinal_de_uma_pessoa
from observatorio import licitacon
from observatorio.referencias import MANIFESTO, ReferenciaInvalida, _sem_chave_repetida, integro, ler_manifesto

LIMITE_ABERTO = 300_000_000  # bytes do CSV já descompactado: o maior dos dois tem 33 milhões
CEIS, CNEP = "CEIS", "CNEP"
CADASTROS = (CEIS, CNEP)

# "ABRAGÊNCIA" está assim na fonte.
_ANTES_DAS_DATAS = ("CADASTRO", "CÓDIGO DA SANÇÃO", "TIPO DE PESSOA", "CPF OU CNPJ DO SANCIONADO", "NOME DO SANCIONADO",
                    "NOME INFORMADO PELO ÓRGÃO SANCIONADOR", "RAZÃO SOCIAL - CADASTRO RECEITA", "NOME FANTASIA - CADASTRO RECEITA",
                    "NÚMERO DO PROCESSO", "CATEGORIA DA SANÇÃO")
_DAS_DATAS_EM_DIANTE = ("DATA INÍCIO SANÇÃO", "DATA FINAL SANÇÃO", "DATA PUBLICAÇÃO", "PUBLICAÇÃO", "DETALHAMENTO DO MEIO DE PUBLICAÇÃO",
                        "DATA DO TRÂNSITO EM JULGADO", "ABRAGÊNCIA DA SANÇÃO", "ÓRGÃO SANCIONADOR", "UF ÓRGÃO SANCIONADOR",
                        "ESFERA ÓRGÃO SANCIONADOR", "FUNDAMENTAÇÃO LEGAL", "DATA ORIGEM INFORMAÇÃO", "ORIGEM INFORMAÇÕES", "OBSERVAÇÕES")
CABECALHO = {CEIS: (*_ANTES_DAS_DATAS, *_DAS_DATAS_EM_DIANTE), CNEP: (*_ANTES_DAS_DATAS, "VALOR DA MULTA", *_DAS_DATAS_EM_DIANTE)}
COLUNAS_DE_NOME = ("NOME DO SANCIONADO", "NOME INFORMADO PELO ÓRGÃO SANCIONADOR", "RAZÃO SOCIAL - CADASTRO RECEITA")

# As que a medição 21 achou nos dois arquivos. Uma nova para a leitura: alguém precisa ver o que ela é.
TIPOS_DE_SANCAO = frozenset({
    "Advertência", "Declaração de Inidoneidade com prazo determinado", "Declaração de Inidoneidade sem prazo determinado", "Demissão",
    "Dissolução compulsória da PJ", "Impedimento/proibição de contratar com prazo determinado",
    "Impedimento/proibição de contratar sem prazo determinado", "Multa", "Perdimento de bens",
    "Proibição de receber incentivos, subsídios, subvenções, doações ou empréstimos", "Publicação extraordinária da decisão condenatória",
    "Suspensão", "Suspensão/Interdição das atividades com prazo determinado", "Suspensão/Interdição das atividades sem prazo determinado"})
ABRANGENCIAS = frozenset({
    "Em outro órgão", "Em todos os Poderes da Esfera do órgão sancionador", "Na Esfera e no Poder do órgão sancionador",
    "No órgão sancionador",
    "Sem Informação", "Todas as Esferas em todos os Poderes"})
ESFERAS = frozenset({"FEDERAL", "ESTADUAL", "MUNICIPAL"})
UFS = frozenset("AC AL AM AP BA CE DF ES GO MA MG MS MT PA PB PE PI PR RJ RN RO RR RS SC SE SP TO".split())

# Motivos do descarte e o que mais a leitura conta.
LIDAS, PESSOA_FISICA, SEM_CNPJ_VALIDO, FIRMA_INDIVIDUAL = "linhas", "pessoa_fisica", "sem_cnpj_valido", "firma_individual_no_nome"
TEXTO_OMITIDO = "texto_omitido_por_ter_documento"
CONTAGENS = (LIDAS, PESSOA_FISICA, SEM_CNPJ_VALIDO, FIRMA_INDIVIDUAL, TEXTO_OMITIDO)

VIGENTE, ANTERIOR, POSTERIOR = "vigente_na_compra", "anterior_a_compra", "posterior_a_compra"
SEM_DATA_FIM, SEM_DATA_DA_COMPRA = "sem_data_fim", "sem_data_da_compra"
SITUACOES = (VIGENTE, ANTERIOR, POSTERIOR, SEM_DATA_FIM, SEM_DATA_DA_COMPRA)

RESSALVA = ("O registro diz que a sanção existe e quais são as datas dela. Não diz se ela alcança o órgão que comprou, se foi suspensa pela "
            "Justiça nem se o contrato é anterior. O arquivo traz só as sanções publicadas no dia: as que terminaram antes podem não estar nele.")

VERSAO_FORMATO = 1
FONTE = "CGU, Portal da Transparência, cadastros CEIS e CNEP"
_CAMPOS_DA_SERIE = {"versao_formato", "fonte", "arquivos", "sancoes", "sha256_conteudo"}
_CAMPOS_DO_ARQUIVO = {"cadastro", "arquivo", "data_referencia", "url", "bytes", "sha256", "coletado_em", "contagem"}

_CSV = re.compile(r"([0-9]{8})_(CEIS|CNEP)\.csv")
_DATA = re.compile(r"([0-9]{2})/([0-9]{2})/([0-9]{4})")
_DATA_ISO = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_HORA = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_CODIGO = re.compile(r"[0-9]{1,12}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_URL = re.compile(r"https://portaldatransparencia\.gov\.br/[A-Za-z0-9/_-]+")
_CPF_NO_TEXTO = FORMA_DE_CPF


class SancaoInvalida(ValueError):
    """O arquivo não segue o contrato. A mensagem diz a linha e o campo, nunca o conteúdo: há CPF e nome de pessoa nele."""


def _recusar(motivo: str):
    raise SancaoInvalida(motivo) from None


class Sancao(NamedTuple):
    """Uma sanção a um CNPJ, com os textos da fonte. Datas em AAAA-MM-DD; `data_fim` é None quando a fonte não informa.

    `uf_do_orgao` e `esfera_do_orgao` vão junto porque a abrangência é relativa a eles: "em todos os Poderes da Esfera do órgão". Uma sanção
    pode aparecer duas vezes com outro código: a fonte repete algumas.
    """
    cadastro: str
    codigo: str
    cnpj: str
    tipo_sancao: str
    abrangencia: str
    orgao_sancionador: str | None
    uf_do_orgao: str | None
    esfera_do_orgao: str | None
    data_inicio: str
    data_fim: str | None
    fundamentacao: str | None


# ---------- leitura ----------

@contextmanager
def abrir(caminho: Path) -> Iterator[tuple[str, str, licitacon.LinhasComTeto]]:
    """O cadastro, a data de referência e as linhas do CSV, já depois do cabeçalho e sem guardar nenhuma.

    O teto por linha é o do leitor do LicitaCon.
    """
    try:
        with zipfile.ZipFile(caminho) as pacote:
            membros = [membro for membro in pacote.infolist() if not membro.is_dir()]
            nome = _CSV.fullmatch(membros[0].filename) if len(membros) == 1 else None
            # O tamanho declarado limita a leitura: o zipfile para nele, e um que não seja o verdadeiro falha na conferência do CRC.
            if nome is None or membros[0].file_size > LIMITE_ABERTO or membros[0].flag_bits & 1:
                _recusar("O zip não tem um CSV só, com o nome esperado, sem senha e de tamanho razoável")
            if membros[0].compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                _recusar("O arquivo de sanções não é um zip íntegro")
            referencia = _dia(f"{nome[1][6:]}/{nome[1][4:6]}/{nome[1][:4]}", "nome do CSV")
            with pacote.open(membros[0]) as bruto, io.TextIOWrapper(bruto, encoding="cp1252", newline="") as texto:
                linhas = licitacon.LinhasComTeto(texto, nome[2], ";")
                if tuple(next(linhas, ())) != CABECALHO[nome[2]]:
                    _recusar(f"{nome[2]}: o cabeçalho não é o esperado")
                yield nome[2], referencia, linhas
    except licitacon.LicitaconInvalido as erro:
        _recusar(str(erro))
    except OSError:
        _recusar("O arquivo de sanções não pôde ser lido")
    except (zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError):
        _recusar("O arquivo de sanções não é um zip íntegro")
    except (UnicodeDecodeError, csv.Error):
        _recusar("O arquivo de sanções não é um CSV na codificação esperada")


def _dia(texto: str, onde: str) -> str:
    achado = _DATA.fullmatch(texto)
    try:
        return date(int(achado[3]), int(achado[2]), int(achado[1])).isoformat()
    except (TypeError, ValueError):
        _recusar(f"{onde} não é um dia no formato DD/MM/AAAA")


def _motivo_do_descarte(linha: dict[str, str]) -> str | None:
    """Por que a linha não pode ficar, ou None. Olha só o documento, o tipo de pessoa e o formato dos nomes."""
    documento = linha["CPF OU CNPJ DO SANCIONADO"]
    if linha["TIPO DE PESSOA"].strip().upper() == "F" or tem_formato_de_cpf(documento):
        return PESSOA_FISICA
    if not cnpj_valido(documento):
        return SEM_CNPJ_VALIDO
    if any(sinal_de_uma_pessoa(nome=linha[coluna]) for coluna in COLUNAS_DE_NOME):
        return FIRMA_INDIVIDUAL
    return None


def ler_sancoes(caminho: Path, contagem: Counter | None = None) -> Iterator[Sancao]:
    """As sanções a CNPJ de um dos zips. O que é de pessoa física não sai da leitura; `contagem` recebe só quantas linhas foram."""
    contagem = Counter() if contagem is None else contagem
    codigos: set[str] = set()
    with abrir(caminho) as (cadastro, _, linhas):
        for campos in linhas:
            onde = f"{cadastro}, linha {linhas.line_num}"
            if len(campos) != len(CABECALHO[cadastro]):
                _recusar(f"{onde}: número de colunas diferente do cabeçalho")
            linha = dict(zip(CABECALHO[cadastro], campos))
            contagem[LIDAS] += 1
            if motivo := _motivo_do_descarte(linha):
                contagem[motivo] += 1
                continue
            yield _sancao(linha, cadastro, onde, codigos, contagem)


def _sancao(linha: dict[str, str], cadastro: str, onde: str, codigos: set[str], contagem: Counter) -> Sancao:
    def da_lista(coluna: str, valores: frozenset[str], obrigatorio: bool = True) -> str | None:
        valor = linha[coluna].strip()
        if valor not in valores and (valor or obrigatorio):
            _recusar(f"{onde}: {coluna} fora da lista conhecida")
        return valor or None

    def livre(coluna: str) -> str | None:
        """Texto escrito por quem registrou a sanção. Com algo no formato de CPF, sai inteiro."""
        valor = " ".join(linha[coluna].split())
        if not valor:
            _recusar(f"{onde}: {coluna} vazio")
        if _CPF_NO_TEXTO.search(valor):
            contagem[TEXTO_OMITIDO] += 1
            return None
        return valor

    if linha["CADASTRO"] != cadastro:
        _recusar(f"{onde}: CADASTRO não é o do arquivo")
    codigo = linha["CÓDIGO DA SANÇÃO"]
    if not _CODIGO.fullmatch(codigo) or codigo in codigos:
        _recusar(f"{onde}: CÓDIGO DA SANÇÃO não é um número ou se repete")
    codigos.add(codigo)
    inicio = _dia(linha["DATA INÍCIO SANÇÃO"], f"{onde}: DATA INÍCIO SANÇÃO")
    fim = _dia(linha["DATA FINAL SANÇÃO"], f"{onde}: DATA FINAL SANÇÃO") if linha["DATA FINAL SANÇÃO"].strip() else None
    if fim is not None and fim < inicio:
        _recusar(f"{onde}: DATA FINAL SANÇÃO é anterior ao início")
    return Sancao(cadastro, codigo, normalizar_documento(linha["CPF OU CNPJ DO SANCIONADO"]), da_lista("CATEGORIA DA SANÇÃO", TIPOS_DE_SANCAO),
                  da_lista("ABRAGÊNCIA DA SANÇÃO", ABRANGENCIAS), livre("ÓRGÃO SANCIONADOR"), da_lista("UF ÓRGÃO SANCIONADOR", UFS, False),
                  da_lista("ESFERA ÓRGÃO SANCIONADOR", ESFERAS, False), inicio, fim, livre("FUNDAMENTAÇÃO LEGAL"))


# ---------- série em JSON ----------

@dataclass(frozen=True)
class SerieDeSancoes:
    """As sanções a CNPJ dos dois cadastros e de onde vieram. É material de trabalho, não de publicação: ver "Privacidade" no módulo."""
    sancoes: tuple[Sancao, ...]
    arquivos: tuple[dict, ...]

    @cached_property
    def por_cnpj(self) -> dict[str, tuple[Sancao, ...]]:
        grupos = defaultdict(list)
        for sancao in self.sancoes:
            grupos[sancao.cnpj].append(sancao)
        return {cnpj: tuple(lista) for cnpj, lista in grupos.items()}

    @cached_property
    def conteudo(self) -> dict:
        """O que vai para o arquivo, com o resumo criptográfico do resto."""
        campos = {"versao_formato": VERSAO_FORMATO, "fonte": FONTE, "arquivos": list(self.arquivos),
                  "sancoes": [sancao._asdict() for sancao in self.sancoes]}
        canonico = json.dumps(campos, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
        return {**campos, "sha256_conteudo": hashlib.sha256(canonico.encode("utf-8")).hexdigest()}


def _serie(sancoes: Iterable[Sancao], arquivos: Iterable[dict]) -> SerieDeSancoes:
    serie = SerieDeSancoes(tuple(sorted(sancoes, key=lambda sancao: sancao[:2])),
                           tuple(sorted(arquivos, key=lambda arquivo: arquivo["cadastro"])))
    cadastros = [arquivo["cadastro"] for arquivo in serie.arquivos]
    if len(set(cadastros)) != len(cadastros) or not {sancao.cadastro for sancao in serie.sancoes} <= set(cadastros):
        _recusar("Há dois arquivos do mesmo cadastro, ou sanção de um cadastro sem arquivo")
    if not serie.sancoes or len({sancao[:2] for sancao in serie.sancoes}) != len(serie.sancoes):
        _recusar("Não há sanção a CNPJ nos arquivos, ou um código se repete")
    return serie


def montar(pasta: Path, nomes: Iterable[str]) -> SerieDeSancoes:
    """A série feita com zips já baixados, um por cadastro, conferidos com o manifesto da pasta. Não usa a rede."""
    pasta, nomes = Path(pasta), sorted(nomes)
    try:
        manifesto = ler_manifesto(pasta)
    except ReferenciaInvalida as erro:
        _recusar(str(erro))
    if not nomes or not all(integro(pasta, nome, manifesto) for nome in nomes):
        _recusar("Falta um arquivo de sanções na pasta, ou ele não bate com o manifesto")
    sancoes, arquivos = [], []
    for nome in nomes:
        contagem = Counter()
        with abrir(pasta / nome) as (cadastro, referencia, _):
            pass
        sancoes += ler_sancoes(pasta / nome, contagem)
        arquivos.append({"cadastro": cadastro, "arquivo": nome.rsplit("/", 1)[-1], "data_referencia": referencia,
                         **{campo: manifesto[nome].get(campo) for campo in ("url", "bytes", "sha256", "coletado_em")},
                         "contagem": {motivo: contagem[motivo] for motivo in CONTAGENS}})
        if not _arquivo_valido(arquivos[-1]):
            _recusar(f"O {MANIFESTO} da pasta não diz direito de onde veio um arquivo de sanções")
    return _serie(sancoes, arquivos)


def salvar(serie: SerieDeSancoes, caminho: Path) -> None:
    """Grava a série num JSON, em `dados/` ou fora de qualquer repositório. A gravação é inteira ou nenhuma."""
    caminho = Path(caminho).resolve()
    if caminho.suffix != ".json" or em_pasta_versionada(caminho):
        raise ValueError("A série de sanções vai para um arquivo .json em dados/ ou fora de qualquer repositório")
    caminho.parent.mkdir(parents=True, exist_ok=True)
    provisorio = caminho.with_suffix(".tmp")
    texto = json.dumps(serie.conteudo, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    try:
        provisorio.write_text(texto + "\n", encoding="utf-8", newline="\n")
        provisorio.replace(caminho)
    finally:
        provisorio.unlink(missing_ok=True)


def _data_iso(texto) -> bool:
    try:
        return isinstance(texto, str) and _DATA_ISO.fullmatch(texto) is not None and bool(date.fromisoformat(texto))
    except ValueError:
        return False


def _texto_livre(valor) -> bool:
    return valor is None or (isinstance(valor, str) and bool(valor) and not _CPF_NO_TEXTO.search(valor))


def _sancao_valida(sancao: Sancao) -> bool:
    if not all(isinstance(valor, str) for valor in (sancao.cadastro, sancao.codigo, sancao.cnpj, sancao.tipo_sancao, sancao.abrangencia)):
        return False
    return (sancao.cadastro in CADASTROS and _CODIGO.fullmatch(sancao.codigo) is not None
            and cnpj_valido(sancao.cnpj) and normalizar_documento(sancao.cnpj) == sancao.cnpj
            and sancao.tipo_sancao in TIPOS_DE_SANCAO and sancao.abrangencia in ABRANGENCIAS
            and (sancao.uf_do_orgao is None or (isinstance(sancao.uf_do_orgao, str) and sancao.uf_do_orgao in UFS))
            and (sancao.esfera_do_orgao is None or (isinstance(sancao.esfera_do_orgao, str) and sancao.esfera_do_orgao in ESFERAS))
            and _texto_livre(sancao.orgao_sancionador) and _texto_livre(sancao.fundamentacao) and _data_iso(sancao.data_inicio)
            and (sancao.data_fim is None or (_data_iso(sancao.data_fim) and sancao.data_fim >= sancao.data_inicio)))


def _arquivo_valido(arquivo) -> bool:
    if not isinstance(arquivo, dict) or set(arquivo) != _CAMPOS_DO_ARQUIVO or not all(
            isinstance(arquivo[campo], str) for campo in _CAMPOS_DO_ARQUIVO - {"bytes", "contagem"}):
        return False
    contagem = arquivo["contagem"]
    return (arquivo["cadastro"] in CADASTROS and re.fullmatch(r"[A-Za-z0-9._-]+", arquivo["arquivo"]) is not None
            and _data_iso(arquivo["data_referencia"]) and _URL.fullmatch(arquivo["url"]) is not None
            and _SHA256.fullmatch(arquivo["sha256"]) is not None and _HORA.fullmatch(arquivo["coletado_em"]) is not None
            and type(arquivo["bytes"]) is int and arquivo["bytes"] > 0
            and isinstance(contagem, dict) and set(contagem) == set(CONTAGENS)
            and all(type(quantas) is int and quantas >= 0 for quantas in contagem.values()))


def carregar(caminho: Path) -> SerieDeSancoes:
    """A série de um arquivo de `salvar`, conferida inteira de novo. O conteúdo tem de dar o mesmo resumo criptográfico."""
    try:
        conteudo = json.loads(Path(caminho).read_text(encoding="utf-8"), object_pairs_hook=_sem_chave_repetida)
    except OSError:
        _recusar("O arquivo da série de sanções não pôde ser lido")
    except (ValueError, RecursionError):
        _recusar("O arquivo da série de sanções não é um JSON válido")
    if not isinstance(conteudo, dict) or set(conteudo) != _CAMPOS_DA_SERIE or type(conteudo["versao_formato"]) is not int \
            or conteudo["versao_formato"] != VERSAO_FORMATO:
        _recusar("O arquivo da série de sanções não é deste formato")
    arquivos, linhas = conteudo["arquivos"], conteudo["sancoes"]
    if not isinstance(arquivos, list) or not all(map(_arquivo_valido, arquivos)):
        _recusar("O arquivo da série de sanções não diz direito de onde veio")
    if not isinstance(linhas, list) or not all(isinstance(linha, dict) and set(linha) == set(Sancao._fields) for linha in linhas):
        _recusar("O arquivo da série de sanções tem um registro com outros campos")
    sancoes = [Sancao(**linha) for linha in linhas]
    if not all(map(_sancao_valida, sancoes)):
        _recusar("O arquivo da série de sanções tem um registro fora do contrato")
    serie = _serie(sancoes, arquivos)
    if serie.conteudo != conteudo:
        _recusar("O conteúdo da série de sanções não bate com o resumo criptográfico dela")
    return serie


# ---------- cruzamento com as compras ----------

class SancaoNaCompra(NamedTuple):
    """Uma sanção ligada a um registro de compra. `situacao` compara as datas e não diz se a sanção alcança o órgão que comprou."""
    registro: int
    data_compra: str | None
    situacao: str
    sancao: Sancao


@dataclass(frozen=True)
class Cruzamento:
    """`encontradas` traz as sanções dos fornecedores com nome. Dos outros, só quantos registros são: `sem_nome` não olha os cadastros."""
    encontradas: tuple[SancaoNaCompra, ...]
    com_nome: int
    sem_nome: int
    ressalva: str = RESSALVA


def situacao_na_compra(data_compra: str | None, data_inicio: str, data_fim: str | None) -> str:
    """Onde a data da compra cai em relação à sanção. O primeiro e o último dia contam como vigentes."""
    if data_compra is None:
        return SEM_DATA_DA_COMPRA
    if not all(_data_iso(valor) for valor in (data_compra, data_inicio, *([data_fim] if data_fim is not None else []))):
        raise ValueError("As datas do cruzamento precisam estar em AAAA-MM-DD")
    if data_compra < data_inicio:
        return POSTERIOR
    if data_fim is None:
        return SEM_DATA_FIM
    return VIGENTE if data_compra <= data_fim else ANTERIOR


def cruzar_sancoes(linhas: Iterable[dict], serie: SerieDeSancoes) -> Cruzamento:
    """As sanções de quem já aparece com nome, por registro de compra.

    `linhas` são as de `fornecedores.aplicar`. Só a classe pessoa jurídica é procurada nos cadastros. Qualquer outra, ou nenhuma, é contada
    em `sem_nome` sem ser procurada, mesmo que a linha traga um documento: dizer que um fornecedor sem nome tem sanção ajudaria a achar quem é.
    """
    encontradas, com_nome, sem_nome = [], 0, 0
    for linha in linhas:
        if linha.get("fornecedor_classe") != PESSOA_JURIDICA:
            sem_nome += 1
            continue
        documento = normalizar_documento(linha["fornecedor_documento"])
        if not cnpj_valido(documento):
            raise ValueError("Há registro de fornecedor com nome e sem CNPJ válido")
        com_nome += 1
        for sancao in serie.por_cnpj.get(documento, ()):
            situacao = situacao_na_compra(linha["data"], sancao.data_inicio, sancao.data_fim)
            encontradas.append(SancaoNaCompra(linha["registro"], linha["data"], situacao, sancao))
    return Cruzamento(tuple(encontradas), com_nome, sem_nome)
