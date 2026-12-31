"""Sanções do CEIS e do CNEP: leitura, descarte de pessoa física, série em JSON, cruzamento e a medição 21. Sem rede, com dados fictícios."""
import copy
import csv
import hashlib
import io
import json
import random
import re
import socket
import traceback
import tracemalloc
import zipfile
from collections import Counter
from pathlib import Path

import pytest

from investigacao import m21_sancoes_fornecedores as m21
from investigacao import privacidade as p
from investigacao.coleta import Coletor, carregar_catalogo
from investigacao.comum import PASTA_DADOS, PASTA_RESULTADOS
from observatorio import exportar, fornecedores, licitacon, precos
from observatorio import referencias as ref
from observatorio import sancoes as s
from tests import ficticio
from tests.compressao import FORA_DO_CONTRATO, conferir_recusa, recomprimir
from tests.ficticio import DISTRIBUIDORA, INDUSTRIA

SEGREDO = "FULANA SECRETA DE EXEMPLO"
CPF_FORMATADO = ".".join(("000", "111", "222")) + "-33"
CPF_DE_OUTRO_JEITO = ("000.111.222 - 33", "000.111.222–33", "000. 111. 222-33", "000.111.222/33", "000111222-33", "000 111 222 33")
CNPJ_ERRADO = DISTRIBUIDORA[:12] + "99"


@pytest.fixture(autouse=True)
def sem_rede(monkeypatch):
    def recusar(*_, **__):
        raise AssertionError("O teste tentou abrir uma conexão")
    monkeypatch.setattr(socket.socket, "connect", recusar)
    monkeypatch.setattr(socket, "create_connection", recusar)


# ---------- fábricas ----------

def linha(codigo=1, cadastro=s.CEIS, documento=DISTRIBUIDORA, **campos) -> dict:
    """Uma linha como a fonte a escreve: datas em DD/MM/AAAA, "ABRAGÊNCIA" sem o N e nome repetido em três colunas."""
    nome = campos.pop("nome", "DISTRIBUIDORA MODELO LTDA")
    base = dict.fromkeys(s.CABECALHO[cadastro], "")
    return {**base, "CADASTRO": cadastro, "CÓDIGO DA SANÇÃO": str(codigo), "TIPO DE PESSOA": "J", "CPF OU CNPJ DO SANCIONADO": documento,
            **dict.fromkeys(s.COLUNAS_DE_NOME, nome), "NÚMERO DO PROCESSO": "0001/2026",
            "CATEGORIA DA SANÇÃO": "Impedimento/proibição de contratar com prazo determinado", "DATA INÍCIO SANÇÃO": "10/03/2026",
            "DATA FINAL SANÇÃO": "10/09/2026", "ABRAGÊNCIA DA SANÇÃO": "No órgão sancionador", "ÓRGÃO SANCIONADOR": "PREFEITURA DE  EXEMPLO",
            "UF ÓRGÃO SANCIONADOR": "PA", "ESFERA ÓRGÃO SANCIONADOR": "MUNICIPAL", "FUNDAMENTAÇÃO LEGAL": "LEI 14133 - ART. 156, III",
            "DATA ORIGEM INFORMAÇÃO": "11/03/2026", "ORIGEM INFORMAÇÕES": "PREFEITURA DE EXEMPLO", **campos}


def pessoa_fisica(codigo=900, **campos) -> dict:
    return linha(codigo, documento=ficticio.CPF, nome=SEGREDO, **{"TIPO DE PESSOA": "F", **campos})


def csv_de(linhas, cadastro=s.CEIS, cabecalho=None) -> bytes:
    saida = io.StringIO(newline="")
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n", quoting=csv.QUOTE_ALL)
    escritor.writerow(cabecalho or s.CABECALHO[cadastro])
    escritor.writerows([campos[coluna] for coluna in s.CABECALHO[cadastro]] for campos in linhas)
    return saida.getvalue().encode("cp1252")


def zipar(caminho: Path, membros: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as pacote:
        for nome, conteudo in membros.items():
            pacote.writestr(nome, conteudo)
    return caminho


def arquivo(pasta: Path, linhas, cadastro=s.CEIS, dia="20261224", **opcoes) -> Path:
    return zipar(pasta / f"{dia}_{cadastro}.zip", {f"{dia}_{cadastro}.csv": csv_de(linhas, cadastro, **opcoes)})


def com_manifesto(pasta: Path, *caminhos: Path) -> list[str]:
    manifesto = {caminho.name: {
        "url": f"https://portaldatransparencia.gov.br/download-de-dados/{caminho.stem[-4:].lower()}/{caminho.stem[:8]}",
        "bytes": caminho.stat().st_size, "sha256": hashlib.sha256(caminho.read_bytes()).hexdigest(), "coletado_em": "2026-12-25T06:00:00Z",
        "tipo": "application/zip", "segundos": 0.1} for caminho in caminhos}
    (pasta / ref.MANIFESTO).write_text(json.dumps(manifesto), encoding="utf-8")
    return sorted(manifesto)


def serie(pasta: Path, *linhas, do_cnep=()) -> s.SerieDeSancoes:
    caminhos = [arquivo(pasta, linhas or [linha()])] + ([arquivo(pasta, do_cnep, s.CNEP)] if do_cnep else [])
    return s.montar(pasta, com_manifesto(pasta, *caminhos))


def multa(codigo=1, **campos) -> dict:
    return linha(codigo, s.CNEP, **{"CATEGORIA DA SANÇÃO": "Multa", "DATA FINAL SANÇÃO": "", "VALOR DA MULTA": "1000,00", **campos})


# ---------- leitura ----------

def test_campos_da_fonte_sao_preservados(tmp_path):
    lida, = s.ler_sancoes(arquivo(tmp_path, [linha(77)]))
    assert lida == s.Sancao(
        cadastro="CEIS", codigo="77", cnpj=DISTRIBUIDORA, tipo_sancao="Impedimento/proibição de contratar com prazo determinado",
        abrangencia="No órgão sancionador", orgao_sancionador="PREFEITURA DE EXEMPLO", uf_do_orgao="PA", esfera_do_orgao="MUNICIPAL",
        data_inicio="2026-03-10", data_fim="2026-09-10", fundamentacao="LEI 14133 - ART. 156, III")
    do_cnep, = s.ler_sancoes(arquivo(tmp_path, [multa(5)], s.CNEP))
    assert (do_cnep.cadastro, do_cnep.tipo_sancao, do_cnep.data_fim) == ("CNEP", "Multa", None)


@pytest.mark.parametrize("abrangencia", sorted(s.ABRANGENCIAS))
def test_abrangencia_sai_como_a_fonte_escreve(tmp_path, abrangencia):
    lida, = s.ler_sancoes(arquivo(tmp_path, [linha(**{"ABRAGÊNCIA DA SANÇÃO": abrangencia})]))
    assert lida.abrangencia == abrangencia


def test_o_que_a_fonte_deixa_vazio_vira_none(tmp_path):
    lida, = s.ler_sancoes(arquivo(tmp_path, [linha(**{"DATA FINAL SANÇÃO": "", "UF ÓRGÃO SANCIONADOR": "", "ESFERA ÓRGÃO SANCIONADOR": ""})]))
    assert (lida.data_fim, lida.uf_do_orgao, lida.esfera_do_orgao) == (None, None, None)


def test_cnpj_pontuado_e_com_letra(tmp_path):
    com_letra = ficticio.cnpj("12ABC34501DE")
    pontuado = f"{DISTRIBUIDORA[:2]}.{DISTRIBUIDORA[2:5]}.{DISTRIBUIDORA[5:8]}/{DISTRIBUIDORA[8:12]}-{DISTRIBUIDORA[12:]}"
    lidas = list(s.ler_sancoes(arquivo(tmp_path, [linha(1, documento=pontuado), linha(2, documento=com_letra.lower())])))
    assert [lida.cnpj for lida in lidas] == [DISTRIBUIDORA, com_letra]


DESCARTADAS = [
    (pessoa_fisica(), s.PESSOA_FISICA), (pessoa_fisica(**{"TIPO DE PESSOA": ""}), s.PESSOA_FISICA),
    (pessoa_fisica(**{"TIPO DE PESSOA": "J"}), s.PESSOA_FISICA), (linha(nome=SEGREDO, **{"TIPO DE PESSOA": "F"}), s.PESSOA_FISICA),
    (linha(documento=CPF_FORMATADO, nome=SEGREDO), s.PESSOA_FISICA), (linha(documento="***.111.222-**", nome=SEGREDO), s.SEM_CNPJ_VALIDO),
    (linha(documento="", nome=SEGREDO), s.SEM_CNPJ_VALIDO), (linha(documento="1234567", nome=SEGREDO), s.SEM_CNPJ_VALIDO),
    (linha(documento=CNPJ_ERRADO, nome=SEGREDO), s.SEM_CNPJ_VALIDO), (linha(documento="0" * 14, nome=SEGREDO), s.SEM_CNPJ_VALIDO),
    (linha(nome=f"{SEGREDO} {ficticio.CPF}"), s.FIRMA_INDIVIDUAL),
    # CPF no meio ou no começo, e o CNPJ inteiro antes do nome.
    *((linha(nome=nome), s.FIRMA_INDIVIDUAL) for nome in (
        f"{SEGREDO} {ficticio.CPF} ME", f"{SEGREDO} {CPF_FORMATADO} LTDA", f"{SEGREDO} 000.111.222 – 33 EPP", f"{SEGREDO} 000111222/33 ME",
        f"{ficticio.CPF} {SEGREDO}", f"33.444.555/0001-{DISTRIBUIDORA[12:]} {SEGREDO}", f"{DISTRIBUIDORA} {SEGREDO}")),
    *((linha(**{coluna: f"{SEGREDO} {CPF_FORMATADO} ME"}), s.FIRMA_INDIVIDUAL) for coluna in s.COLUNAS_DE_NOME),
    *((linha(**{coluna: f"33.444.555 {SEGREDO}"}), s.FIRMA_INDIVIDUAL) for coluna in s.COLUNAS_DE_NOME)]


@pytest.mark.parametrize("de_pessoa,motivo", DESCARTADAS)
def test_linha_de_pessoa_fisica_some_na_leitura(tmp_path, de_pessoa, motivo):
    contagem = Counter()
    caminho = arquivo(tmp_path, [de_pessoa, linha(2, documento=INDUSTRIA)])
    lidas = list(s.ler_sancoes(caminho, contagem))
    assert [lida.cnpj for lida in lidas] == [INDUSTRIA] and contagem == {s.LIDAS: 2, motivo: 1}
    s.salvar(s.montar(tmp_path, com_manifesto(tmp_path, caminho)), tmp_path / "x.json")
    gravado = (tmp_path / "x.json").read_text(encoding="utf-8")
    assert not any(segredo in gravado + repr(lidas) for segredo in ("SECRETA", ficticio.CPF, CPF_FORMATADO, CNPJ_ERRADO, "1234567"))


@pytest.mark.parametrize("nome", ["DISTRIBUIDORA MODELO LTDA CNPJ 33.444.555/0001-81", "CONSORCIO MODELO 2025/2026", "POSTO 2000 MODELO LTDA"])
def test_numero_na_razao_social_de_empresa_nao_descarta_a_sancao(tmp_path, nome):
    contagem = Counter()
    lida, = s.ler_sancoes(arquivo(tmp_path, [linha(nome=nome)]), contagem)
    assert lida.cnpj == DISTRIBUIDORA and contagem == {s.LIDAS: 1}


def test_descarte_vem_antes_de_ler_o_resto_da_linha(tmp_path):
    """Data ruim numa linha de pessoa física não para a leitura nem vira mensagem: a linha já não existe."""
    ruim = {"DATA INÍCIO SANÇÃO": "ontem", "ABRAGÊNCIA DA SANÇÃO": "nova", "CÓDIGO DA SANÇÃO": "x"}
    assert len(list(s.ler_sancoes(arquivo(tmp_path, [pessoa_fisica(**ruim), linha()])))) == 1


def test_nenhum_nome_ou_processo_fica_guardado(tmp_path):
    cheia = linha(**{"NOME FANTASIA - CADASTRO RECEITA": "FANTASIA SECRETA", "OBSERVAÇÕES": f"SOCIA {SEGREDO}", "NÚMERO DO PROCESSO": ficticio.CPF,
                     "DETALHAMENTO DO MEIO DE PUBLICAÇÃO": SEGREDO})
    texto = json.dumps(serie(tmp_path, cheia).conteudo, ensure_ascii=False)
    assert "SECRETA" not in texto and "DISTRIBUIDORA" not in texto and ficticio.CPF not in texto
    assert not {"nome", "razao_social", "processo", "observacoes"} & set(s.Sancao._fields)


@pytest.mark.parametrize("coluna,campo", [("FUNDAMENTAÇÃO LEGAL", "fundamentacao"), ("ÓRGÃO SANCIONADOR", "orgao_sancionador")])
@pytest.mark.parametrize("documento", [ficticio.CPF, CPF_FORMATADO, *CPF_DE_OUTRO_JEITO])
def test_texto_livre_com_cpf_sai_inteiro(tmp_path, coluna, campo, documento):
    contagem = Counter()
    lida, = s.ler_sancoes(arquivo(tmp_path, [linha(**{coluna: f"LEI 14133, CONTRA {documento}"})]), contagem)
    assert getattr(lida, campo) is None and contagem[s.TEXTO_OMITIDO] == 1
    outra, = s.ler_sancoes(arquivo(tmp_path, [linha(**{coluna: "PROCESSO 00000.000000/0000-00"})]))
    assert getattr(outra, campo) == "PROCESSO 00000.000000/0000-00"  # número de processo não é CPF


@pytest.mark.parametrize("texto", ["MULTA DE R$ 123.456.789,09", "MOTOR 220/380/440 60 HZ", "DE 10/03/2026 A 10/09/2026", "LEI 14.133/2021, ART. 156",
                                   "PROCESSO 0001234-56.2026.8.14.0301", "CNPJ 33.444.555/0001-81"])
def test_texto_livre_com_outro_numero_continua(tmp_path, texto):
    contagem = Counter()
    lida, = s.ler_sancoes(arquivo(tmp_path, [linha(**{"FUNDAMENTAÇÃO LEGAL": texto})]), contagem)
    assert lida.fundamentacao == texto and contagem[s.TEXTO_OMITIDO] == 0


@pytest.mark.parametrize("coluna,valor", [
    ("CADASTRO", "CNEP"), ("CÓDIGO DA SANÇÃO", ""), ("CÓDIGO DA SANÇÃO", "SEGREDO"), ("CATEGORIA DA SANÇÃO", "SEGREDO"), ("CATEGORIA DA SANÇÃO", ""),
    ("ABRAGÊNCIA DA SANÇÃO", "SEGREDO"), ("ABRAGÊNCIA DA SANÇÃO", ""), ("UF ÓRGÃO SANCIONADOR", "XX"), ("ESFERA ÓRGÃO SANCIONADOR", "SEGREDO"),
    ("ÓRGÃO SANCIONADOR", " "), ("FUNDAMENTAÇÃO LEGAL", ""), ("DATA INÍCIO SANÇÃO", ""), ("DATA INÍCIO SANÇÃO", "31/02/2026"),
    ("DATA INÍCIO SANÇÃO", "2026-03-10"), ("DATA INÍCIO SANÇÃO", "10/3/2026"), ("DATA FINAL SANÇÃO", "SEGREDO"),
    ("DATA FINAL SANÇÃO", "09/03/2026")])
def test_fora_do_contrato_diz_linha_e_campo_sem_o_conteudo(tmp_path, coluna, valor):
    caminho = arquivo(tmp_path, [linha(1), linha(2, nome="EMPRESA SEGREDO LTDA", **{coluna: valor})])
    with pytest.raises(s.SancaoInvalida, match=f"CEIS, linha 3: {coluna}") as erro:
        list(s.ler_sancoes(caminho))
    assert "SEGREDO" not in str(erro.value) and DISTRIBUIDORA not in str(erro.value)


def test_erro_original_nao_aparece_no_rastro(tmp_path):
    """O erro de codificação do Python traz os bytes lidos, e o rastro mostraria os dois."""
    caminho = zipar(tmp_path / "x.zip", {"20261224_CEIS.csv": csv_de([linha(nome=SEGREDO)]).replace(b"0001/2026", b"\x81")})
    with pytest.raises(s.SancaoInvalida) as erro:
        list(s.ler_sancoes(caminho))
    assert isinstance(erro.value.__context__, UnicodeDecodeError) and erro.value.__suppress_context__
    assert "SECRETA" not in "".join(traceback.format_exception(erro.value))


@pytest.mark.parametrize("cadastro", s.CADASTROS)
def test_linha_sem_quebra_acima_do_teto_para_sem_encher_a_memoria(tmp_path, cadastro):
    gigante = 30_000_000
    corpo = csv_de([linha(cadastro=cadastro)], cadastro) + SEGREDO.encode("cp1252") + b"x" * gigante
    caminho = zipar(tmp_path / "x.zip", {f"20261224_{cadastro}.csv": corpo})
    assert caminho.stat().st_size < 100_000
    tracemalloc.start()
    try:
        with pytest.raises(s.SancaoInvalida, match=f"^{cadastro}, linha 3: passa de {licitacon.LIMITE_DA_LINHA} caracteres$") as erro:
            list(s.ler_sancoes(caminho))
        assert tracemalloc.get_traced_memory()[1] < gigante // 3
    finally:
        tracemalloc.stop()
    assert erro.value.__suppress_context__ and "SECRETA" not in "".join(traceback.format_exception(erro.value, limit=0))


def test_teto_vale_para_o_cabecalho_e_conta_as_quebras_entre_aspas(tmp_path):
    """Também na medição 21, que lê o arquivo pela mesma porta."""
    quebras = b'"\n";' * (licitacon.LIMITE_DA_LINHA // 2)
    for corpo, numero in ((b"x" * (licitacon.LIMITE_DA_LINHA + 1), 1), (csv_de([linha()]) + quebras, 3)):
        caminho = zipar(tmp_path / "x.zip", {"20261224_CEIS.csv": corpo})
        with pytest.raises(s.SancaoInvalida, match=f"^CEIS, linha {numero}: passa de"):
            list(s.ler_sancoes(caminho))
        with pytest.raises(s.SancaoInvalida, match=f"^CEIS, linha {numero}: passa de"):
            m21.descrever_linhas(caminho)


def test_teto_e_por_linha_e_nao_pelo_arquivo(tmp_path, monkeypatch):
    linhas = [linha(numero, **{"OBSERVAÇÕES": "PRIMEIRA\nSEGUNDA"}) for numero in range(1, 6)]
    caminho, cabecalho = arquivo(tmp_path, linhas), len(csv_de([]))
    maior = max(cabecalho, *(len(csv_de([campos])) - cabecalho for campos in linhas))
    monkeypatch.setattr(licitacon, "LIMITE_DA_LINHA", maior)
    assert len(list(s.ler_sancoes(caminho))) == 5
    monkeypatch.setattr(licitacon, "LIMITE_DA_LINHA", maior - 1)
    with pytest.raises(s.SancaoInvalida, match="passa de"):
        list(s.ler_sancoes(caminho))


def test_numero_da_linha_conta_as_quebras_dentro_de_um_campo(tmp_path):
    """É a linha do arquivo, a que um editor mostra, e não a ordem do registro."""
    caminho = arquivo(tmp_path, [linha(1, **{"OBSERVAÇÕES": "PRIMEIRA\nSEGUNDA"}), linha(2, **{"CATEGORIA DA SANÇÃO": "nova"})])
    with pytest.raises(s.SancaoInvalida, match="^CEIS, linha 4: CATEGORIA"):
        list(s.ler_sancoes(caminho))


def test_sancao_de_um_dia_so(tmp_path):
    lida, = s.ler_sancoes(arquivo(tmp_path, [linha(**{"DATA FINAL SANÇÃO": "10/03/2026"})]))
    assert lida.data_inicio == lida.data_fim == "2026-03-10"


def test_codigo_repetido_e_coluna_a_menos(tmp_path):
    with pytest.raises(s.SancaoInvalida, match="linha 3: CÓDIGO DA SANÇÃO"):
        list(s.ler_sancoes(arquivo(tmp_path, [linha(7), linha(7, documento=INDUSTRIA)])))
    curto = csv_de([linha()]).rstrip(b"\r\n").rsplit(b";", 1)[0] + b"\r\n"
    with pytest.raises(s.SancaoInvalida, match="linha 2: número de colunas"):
        list(s.ler_sancoes(zipar(tmp_path / "x.zip", {"20261224_CEIS.csv": curto})))


def test_cabecalho_diferente_para_antes_da_primeira_linha(tmp_path):
    corrigido = [coluna.replace("ABRAGÊNCIA", "ABRANGÊNCIA") for coluna in s.CABECALHO[s.CEIS]]
    for caminho in (arquivo(tmp_path, [linha()], cabecalho=corrigido), zipar(tmp_path / "t.zip", {"20261224_CNEP.csv": csv_de([linha()])}),
                    zipar(tmp_path / "v.zip", {"20261224_CEIS.csv": b""})):
        with pytest.raises(s.SancaoInvalida, match="cabeçalho"):
            list(s.ler_sancoes(caminho))


# ---------- zip ----------

@pytest.mark.parametrize("membros", [
    {}, {"20261224_CEIS.csv": b"x", "outro.csv": b"x"}, {"CEIS.csv": b"x"}, {"20261224_CEIS.txt": b"x"}, {"../20261224_CEIS.csv": b"x"},
    {"20261224_CEAF.csv": b"x"}])
def test_zip_com_outro_conteudo(tmp_path, membros):
    with pytest.raises(s.SancaoInvalida, match="CSV só"):
        list(s.ler_sancoes(zipar(tmp_path / "x.zip", membros)))


def test_dia_impossivel_no_nome_do_csv(tmp_path):
    with pytest.raises(s.SancaoInvalida, match="nome do CSV"):
        list(s.ler_sancoes(arquivo(tmp_path, [linha()], dia="20261332")))


def test_zip_que_cresce_demais_nem_e_aberto(tmp_path, monkeypatch):
    enorme = zipar(tmp_path / "x.zip", {"20261224_CEIS.csv": b"0" * 5_000_000})
    assert enorme.stat().st_size < 10_000
    monkeypatch.setattr(s, "LIMITE_ABERTO", 4_999_999)
    monkeypatch.setattr(zipfile.ZipFile, "open", lambda *_, **__: pytest.fail("abriu o CSV"))
    with pytest.raises(s.SancaoInvalida, match="tamanho razoável"):
        list(s.ler_sancoes(enorme))


def test_tamanho_declarado_falso_nao_passa(tmp_path):
    """O zip diz que o CSV é pequeno e traz um grande: a leitura para no tamanho declarado e a conferência do CRC falha."""
    caminho = arquivo(tmp_path, [linha(n) for n in range(1, 2000)])
    bruto = caminho.read_bytes()
    with zipfile.ZipFile(caminho) as pacote:
        tamanho = pacote.infolist()[0].file_size
    caminho.write_bytes(bruto.replace(tamanho.to_bytes(4, "little"), (tamanho // 2).to_bytes(4, "little")))
    with pytest.raises(s.SancaoInvalida):
        list(s.ler_sancoes(caminho))


def test_arquivo_corrompido(tmp_path):
    inteiro = arquivo(tmp_path, [linha(n) for n in range(1, 400)]).read_bytes()
    meio = len(inteiro) // 3
    casos = {"cortado": inteiro[:meio], "mexido": inteiro[:meio] + bytes(200) + inteiro[meio + 200:], "vazio": b"", "outro": b"nao e zip"}
    com_senha = bytearray(inteiro)
    for marca, posicao in ((b"PK\x03\x04", 6), (b"PK\x01\x02", 8)):
        com_senha[com_senha.index(marca) + posicao] |= 1
    # Outro método de compressão, que o Python não lê, e o fluxo comprimido estragado logo no começo.
    outro_metodo = bytearray(inteiro)
    for marca, posicao in ((b"PK\x03\x04", 8), (b"PK\x01\x02", 10)):
        outro_metodo[outro_metodo.index(marca) + posicao] = 97
    comeco = 30 + len("20261224_CEIS.csv")
    casos |= {"metodo": bytes(outro_metodo), "fluxo": inteiro[:comeco] + b"\xff" * 50 + inteiro[comeco + 50:]}
    for nome, conteudo in {**casos, "senha": bytes(com_senha)}.items():
        (tmp_path / nome).write_bytes(conteudo)
        with pytest.raises(s.SancaoInvalida):
            list(s.ler_sancoes(tmp_path / nome))
    with pytest.raises(s.SancaoInvalida, match="não pôde ser lido"):
        list(s.ler_sancoes(tmp_path / "nada.zip"))


@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_zip_em_outro_metodo_e_recusado_sem_abrir(tmp_path, monkeypatch, metodo, estragado):
    caminho = arquivo(tmp_path, [linha(), pessoa_fisica()])
    caminho.write_bytes(recomprimir(caminho.read_bytes(), metodo, estragado))
    conferir_recusa(monkeypatch, lambda: list(s.ler_sancoes(caminho)), s.SancaoInvalida, "^O arquivo de sanções não é um zip íntegro$",
                    [SEGREDO, ficticio.CPF])


@pytest.mark.parametrize("estrago", [lambda c: c.replace("PREFEITURA DE  EXEMPLO".encode(), b"\x81"), lambda c: c + b'"aberta',
                                     lambda c: c.replace(b'"PA"', b'"P"A'), lambda c: c.replace(b"0001/2026", b"9" * 200_000)],
                         ids=["codificacao", "aspas", "aspas-no-meio", "campo-enorme"])
def test_csv_ilegivel(tmp_path, estrago):
    with pytest.raises(s.SancaoInvalida):
        list(s.ler_sancoes(zipar(tmp_path / "x.zip", {"20261224_CEIS.csv": estrago(csv_de([linha()]))})))


# ---------- série em JSON ----------

def test_ida_e_volta(tmp_path):
    original = serie(tmp_path, linha(2), linha(1, documento=INDUSTRIA), pessoa_fisica(), do_cnep=[multa(2)])
    s.salvar(original, tmp_path / "nova" / "sancoes.json")
    lida = s.carregar(tmp_path / "nova" / "sancoes.json")
    assert lida == original and [sancao[:2] for sancao in lida.sancoes] == [("CEIS", "1"), ("CEIS", "2"), ("CNEP", "2")]
    assert [a.name for a in (tmp_path / "nova").iterdir()] == ["sancoes.json"] and b"\r" not in (tmp_path / "nova" / "sancoes.json").read_bytes()
    do_ceis = lida.arquivos[0]
    assert (do_ceis["cadastro"], do_ceis["data_referencia"], do_ceis["contagem"][s.PESSOA_FISICA]) == ("CEIS", "2026-12-24", 1)
    assert {cnpj: len(lista) for cnpj, lista in lida.por_cnpj.items()} == {DISTRIBUIDORA: 2, INDUSTRIA: 1}


def test_montar_confere_o_manifesto_e_os_cadastros(tmp_path):
    caminho = arquivo(tmp_path, [linha()])
    nomes = com_manifesto(tmp_path, caminho)
    for pedidos in ([], ["20261223_CEIS.zip"]):
        with pytest.raises(s.SancaoInvalida, match="manifesto"):
            s.montar(tmp_path, pedidos)
    caminho.write_bytes(caminho.read_bytes() + b"x")
    with pytest.raises(s.SancaoInvalida, match="manifesto"):
        s.montar(tmp_path, nomes)
    dois_dias = com_manifesto(tmp_path, arquivo(tmp_path, [linha(1)]), arquivo(tmp_path, [linha(2)], dia="20261223"))
    with pytest.raises(s.SancaoInvalida, match="mesmo cadastro"):
        s.montar(tmp_path, dois_dias)
    with pytest.raises(s.SancaoInvalida, match="Não há sanção"):
        serie(tmp_path, pessoa_fisica())


@pytest.mark.parametrize("conteudo", [b"", b'{"SECRETA": ', b'{"SECRETA": {}, "SECRETA": {}}', b'["SECRETA"]', b'{"SECRETA": "\xff"}',
                                      b'{"20261224_CEIS.zip": "SECRETA"}'],
                         ids=["vazio", "quebrado", "chave-repetida", "lista", "outra-codificacao", "entrada-em-texto"])
def test_manifesto_corrompido_vira_erro_de_sancao(tmp_path, conteudo):
    caminho = arquivo(tmp_path, [linha()])
    (tmp_path / ref.MANIFESTO).write_bytes(conteudo)
    with pytest.raises(s.SancaoInvalida, match="manifesto") as erro:
        s.montar(tmp_path, [caminho.name])
    assert erro.value.__cause__ is None and "SECRETA" not in "".join(traceback.format_exception(erro.value, limit=0))


@pytest.mark.parametrize("troca", [
    {"url": None}, {"bytes": None}, {"coletado_em": None}, {"url": None, "bytes": None, "coletado_em": None},
    {"url": "https://exemplo.org/SECRETA"}, {"url": "http://portaldatransparencia.gov.br/SECRETA"}, {"url": ["SECRETA"]}, {"bytes": 0},
    {"bytes": True}, {"bytes": "SECRETA"}, {"coletado_em": "SECRETA"}, {"coletado_em": "2026-12-25"}], ids=str)
def test_montar_recusa_procedencia_incompleta_ou_fora_do_contrato(tmp_path, troca):
    """O SHA-256 está certo: só a procedência recusa. Em `troca`, None tira o campo."""
    nome, = com_manifesto(tmp_path, arquivo(tmp_path, [linha()]))
    dados = {**ref.ler_manifesto(tmp_path)[nome], **troca}
    manifesto = {nome: {campo: valor for campo, valor in dados.items() if valor is not None}}
    (tmp_path / ref.MANIFESTO).write_text(json.dumps(manifesto), encoding="utf-8")
    with pytest.raises(s.SancaoInvalida, match="manifesto") as erro:
        s.montar(tmp_path, [nome])
    assert erro.value.__cause__ is None and "SECRETA" not in "".join(traceback.format_exception(erro.value, limit=0))


def refazer(conteudo: dict) -> dict:
    """O resumo criptográfico certo para um conteúdo mexido: só o contrato pode recusar."""
    campos = {campo: valor for campo, valor in conteudo.items() if campo != "sha256_conteudo"}
    texto = json.dumps(campos, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {**campos, "sha256_conteudo": hashlib.sha256(texto.encode()).hexdigest()}


def _na_sancao(**campos):
    return lambda conteudo: conteudo["sancoes"][0].update(campos)


def _no_arquivo(**campos):
    return lambda conteudo: conteudo["arquivos"][0].update(campos)


# Com o resumo refeito, cada uma destas é só outro arquivo válido. Sem refazer, são recusadas.
MEXIDAS_NO_VALOR = [_na_sancao(data_fim=None), _na_sancao(abrangencia="Sem Informação"), lambda conteudo: conteudo["sancoes"].pop()]
MEXIDAS = [
    _na_sancao(cnpj=ficticio.CPF), _na_sancao(cnpj=CNPJ_ERRADO), _na_sancao(cnpj=f"{DISTRIBUIDORA[:8]}/{DISTRIBUIDORA[8:]}"), _na_sancao(cnpj=None),
    _na_sancao(nome=SEGREDO), _na_sancao(fundamentacao=f"CONTRA {ficticio.CPF}"),
    _na_sancao(orgao_sancionador=CPF_FORMATADO), _na_sancao(orgao_sancionador=CPF_DE_OUTRO_JEITO[0]), _na_sancao(fundamentacao=""),
    _na_sancao(tipo_sancao="outra"), _na_sancao(tipo_sancao=["Multa"]), _na_sancao(abrangencia="outra"), _na_sancao(uf_do_orgao="XX"),
    _na_sancao(uf_do_orgao=["PA"]), _na_sancao(esfera_do_orgao="DISTRITAL"),
    _na_sancao(data_inicio="10/03/2026"), _na_sancao(data_inicio="2026-02-30"),
    _na_sancao(data_inicio=None), _na_sancao(data_fim="2026-03-09"), _na_sancao(data_fim=""),
    _na_sancao(cadastro="CNEP"), _na_sancao(cadastro="CEAF"),
    _na_sancao(codigo="x"), _na_sancao(codigo=1), _no_arquivo(url="https://exemplo.org/x"), _no_arquivo(url="javascript:alert(1)"),
    _no_arquivo(sha256="x"), _no_arquivo(bytes=True), _no_arquivo(bytes=0), _no_arquivo(arquivo="../x"), _no_arquivo(coletado_em="ontem"),
    _no_arquivo(data_referencia="24/12/2026"), _no_arquivo(contagem={}), _no_arquivo(contagem=dict.fromkeys(s.CONTAGENS, -1)), _no_arquivo(a_mais=1),
    lambda conteudo: conteudo.update(versao_formato=2), lambda conteudo: conteudo.update(versao_formato=True),
    lambda conteudo: conteudo.update(fonte="outra"), lambda conteudo: conteudo.update(a_mais=1), lambda conteudo: conteudo.pop("arquivos"),
    lambda conteudo: conteudo.update(arquivos=[]), lambda conteudo: conteudo.update(sancoes=[]), lambda conteudo: conteudo.update(sancoes={}),
    lambda conteudo: conteudo["sancoes"].reverse(), lambda conteudo: conteudo["sancoes"].append(conteudo["sancoes"][-1]),
    lambda conteudo: conteudo["arquivos"].append(conteudo["arquivos"][0])]


@pytest.mark.parametrize("mexer,com_resumo_refeito",
                         [*((mexer, False) for mexer in MEXIDAS_NO_VALOR + MEXIDAS), *((mexer, True) for mexer in MEXIDAS)])
def test_arquivo_adulterado_e_recusado(tmp_path, mexer, com_resumo_refeito):
    original = serie(tmp_path, linha(1), linha(2)).conteudo
    conteudo = copy.deepcopy(original)
    mexer(conteudo)
    assert json.dumps(conteudo) != json.dumps(original)  # pelo texto: em Python, True é igual a 1
    (tmp_path / "x.json").write_text(json.dumps(refazer(conteudo) if com_resumo_refeito else conteudo), encoding="utf-8")
    with pytest.raises(s.SancaoInvalida) as erro:
        s.carregar(tmp_path / "x.json")
    assert ficticio.CPF not in str(erro.value) and "SECRETA" not in str(erro.value)


@pytest.mark.parametrize("texto", ["", "{", "[]", "null", '{"versao_formato": 1, "versao_formato": 1}', "[" * 100_000])
def test_arquivo_que_nao_e_a_serie(tmp_path, texto):
    (tmp_path / "x.json").write_text(texto, encoding="utf-8")
    with pytest.raises(s.SancaoInvalida):
        s.carregar(tmp_path / "x.json")
    with pytest.raises(s.SancaoInvalida, match="não pôde ser lido"):
        s.carregar(tmp_path / "nada.json")


@pytest.mark.parametrize("onde", ["sancoes.json", "docs/sancoes.json", "investigacao/resultados/sancoes.json", "dados/../sancoes.json"])
def test_nao_grava_em_pasta_versionada(tmp_path, onde):
    destino = PASTA_DADOS.parent / onde
    with pytest.raises(ValueError, match="dados/"):
        s.salvar(serie(tmp_path), destino)
    assert not destino.exists()
    with pytest.raises(ValueError, match="json"):
        s.salvar(serie(tmp_path), tmp_path / "sancoes.csv")


def test_falha_na_gravacao_da_serie_preserva_o_arquivo_e_nao_deixa_sobra(tmp_path, monkeypatch):
    feita, destino = serie(tmp_path), tmp_path / "saida" / "sancoes.json"
    s.salvar(feita, destino)
    antes = destino.read_bytes()

    def falhar(*_):
        raise PermissionError("arquivo em uso")
    monkeypatch.setattr(Path, "replace", falhar)
    with pytest.raises(PermissionError, match="em uso"):
        s.salvar(feita, destino)
    assert [item.name for item in destino.parent.iterdir()] == ["sancoes.json"] and destino.read_bytes() == antes


# ---------- datas ----------

@pytest.mark.parametrize("compra,fim,esperada", [
    ("2026-03-09", "2026-09-10", s.POSTERIOR), ("2026-03-10", "2026-09-10", s.VIGENTE), ("2026-03-11", "2026-09-10", s.VIGENTE),
    ("2026-09-09", "2026-09-10", s.VIGENTE), ("2026-09-10", "2026-09-10", s.VIGENTE), ("2026-09-11", "2026-09-10", s.ANTERIOR),
    ("2026-03-10", "2026-03-10", s.VIGENTE), ("2026-03-11", "2026-03-10", s.ANTERIOR),
    ("2026-03-09", None, s.POSTERIOR), ("2026-03-10", None, s.SEM_DATA_FIM), ("2099-01-01", None, s.SEM_DATA_FIM),
    (None, "2026-09-10", s.SEM_DATA_DA_COMPRA), (None, None, s.SEM_DATA_DA_COMPRA)])
def test_situacao_nas_fronteiras(compra, fim, esperada):
    assert s.situacao_na_compra(compra, "2026-03-10", fim) == esperada


@pytest.mark.parametrize("datas", [("2026-09-10T00:00:00", "2026-03-10", "2026-09-10"), ("10/09/2026", "2026-03-10", None), ("", "2026-03-10", None),
                                   ("2026-09-10", "10/03/2026", None), ("2026-09-10", "2026-03-10", ""), ("20260910", "2026-03-10", None)])
def test_data_em_outro_formato_nao_e_comparada(datas):
    """Com hora no fim, a compra do último dia pareceria do dia seguinte."""
    with pytest.raises(ValueError, match="AAAA-MM-DD"):
        s.situacao_na_compra(*datas)


# ---------- cruzamento ----------

def compra(registro=1, classe=p.PESSOA_JURIDICA, documento=DISTRIBUIDORA, data="2026-05-01", **campos) -> dict:
    return {"registro": registro, "data": data, "fornecedor_classe": classe, "fornecedor_documento": documento, "esfera": "M", "uf": "PA", **campos}


class SoOlhaVisiveis(dict):
    """Anota quem foi procurado."""
    def __init__(self, *dados):
        super().__init__(*dados)
        self.procurados = []

    def get(self, chave, padrao=None):
        self.procurados.append(chave)
        return super().get(chave, padrao)


def vigiada(original: s.SerieDeSancoes) -> s.SerieDeSancoes:
    original.__dict__["por_cnpj"] = SoOlhaVisiveis(original.por_cnpj)
    return original


def test_cruzamento_preserva_a_sancao_inteira(tmp_path):
    da_serie = serie(tmp_path, linha(1), linha(2, **{"DATA FINAL SANÇÃO": ""}), do_cnep=[multa(3)])
    feito = s.cruzar_sancoes([compra(10), compra(11, data="2025-01-01"), compra(12, documento=INDUSTRIA)], da_serie)
    assert [(achada.registro, achada.situacao, achada.sancao.cadastro, achada.sancao.codigo) for achada in feito.encontradas] == [
        (10, s.VIGENTE, "CEIS", "1"), (10, s.SEM_DATA_FIM, "CEIS", "2"), (10, s.SEM_DATA_FIM, "CNEP", "3"),
        (11, s.POSTERIOR, "CEIS", "1"), (11, s.POSTERIOR, "CEIS", "2"), (11, s.POSTERIOR, "CNEP", "3")]
    assert all(achada.sancao in da_serie.sancoes for achada in feito.encontradas)
    assert (feito.com_nome, feito.sem_nome, feito.ressalva) == (3, 0, s.RESSALVA)


@pytest.mark.parametrize("classe", [*p.MASCARADOS, None, "", "PESSOA JURÍDICA", "pessoa_juridica"])
def test_fornecedor_sem_nome_nao_e_nem_procurado(tmp_path, classe):
    """O CNPJ está no CEIS e veio na linha por engano: mesmo assim, o cruzamento não olha."""
    da_serie = vigiada(serie(tmp_path))
    feito = s.cruzar_sancoes([compra(1, classe)], da_serie)
    assert (feito.encontradas, feito.com_nome, feito.sem_nome) == ((), 0, 1) and da_serie.por_cnpj.procurados == []
    assert DISTRIBUIDORA not in repr(feito)


def test_linha_sem_classe_de_fornecedor(tmp_path):
    assert s.cruzar_sancoes([{"registro": 1, "data": "2026-05-01", "fornecedor_documento": DISTRIBUIDORA}], serie(tmp_path)).sem_nome == 1


@pytest.mark.parametrize("documento", [None, "", ficticio.CPF, CNPJ_ERRADO])
def test_fornecedor_com_nome_precisa_de_cnpj(tmp_path, documento):
    with pytest.raises(ValueError, match="sem CNPJ válido") as erro:
        s.cruzar_sancoes([compra(documento=documento)], serie(tmp_path))
    assert not documento or documento not in str(erro.value)


def test_sancao_de_outra_filial_nao_e_ligada(tmp_path):
    outra = ficticio.cnpj(f"{DISTRIBUIDORA[:8]}0002")
    feito = s.cruzar_sancoes([compra()], serie(tmp_path, linha(documento=outra)))
    assert feito.encontradas == () and feito.com_nome == 1


def linhas_da_carga(cadastro) -> list[dict]:
    registros = precos.juntar(ficticio.carga().lotes)["registros"]
    linhas = precos.tratar(registros)
    fornecedores.aplicar(linhas, registros, cadastro)
    return linhas


def test_da_carga_ao_cruzamento_so_sai_quem_ja_tem_nome(tmp_path):
    """Todos os mascarados da carga fictícia estão no CEIS. Nenhum deles aparece no resultado."""
    mascarados = [ficticio.MEI, ficticio.SLU, ficticio.MATRIZ, ficticio.FILIAL, ficticio.AUSENTE]
    da_serie = vigiada(serie(tmp_path, *(linha(n, documento=documento) for n, documento in enumerate([DISTRIBUIDORA, INDUSTRIA, *mascarados], 1))))
    linhas = linhas_da_carga(ficticio.cadastro())
    feito = s.cruzar_sancoes(linhas, da_serie)
    assert {achada.sancao.cnpj for achada in feito.encontradas} == {DISTRIBUIDORA, INDUSTRIA}
    assert not set(da_serie.por_cnpj.procurados) & set(mascarados) and not any(documento[:8] in repr(feito) for documento in mascarados)
    assert feito.sem_nome == sum(1 for item in linhas if item["fornecedor_classe"] != p.PESSOA_JURIDICA) > 0
    assert feito.com_nome + feito.sem_nome == len(linhas)


def test_sem_o_cadastro_da_receita_ninguem_e_procurado(tmp_path):
    da_serie = vigiada(serie(tmp_path))
    linhas = linhas_da_carga(fornecedores.SEM_CADASTRO)
    assert s.cruzar_sancoes(linhas, da_serie).sem_nome == len(linhas) and da_serie.por_cnpj.procurados == []


# ---------- neutralidade ----------

VEDADAS = "|".join(("irreg" + "ular", "il" + "egal", "il" + "ícit", "frau" + "de", "suspe" + "it", "superfat" + "ur",
                    r"\bdes" + "vio", "culpad", "corrupt"))


def test_o_modulo_e_a_medicao_nao_julgam_a_compra():
    for caminho in (Path(s.__file__), Path(m21.__file__), PASTA_RESULTADOS / "m21_sancoes_fornecedores.json"):
        assert not re.search(VEDADAS, caminho.read_text(encoding="utf-8"), re.I), caminho.name
    assert set(s.SITUACOES) == {"vigente_na_compra", "anterior_a_compra", "posterior_a_compra", "sem_data_fim", "sem_data_da_compra"}
    assert "Não diz se ela alcança o órgão que comprou" in s.RESSALVA and "podem não estar nele" in s.RESSALVA


# ---------- medição 21 ----------

RESULTADO = PASTA_RESULTADOS / "m21_sancoes_fornecedores.json"


@pytest.fixture(scope="module")
def medido() -> dict:
    return json.loads(RESULTADO.read_text(encoding="utf-8"))


def test_o_contrato_do_modulo_e_o_que_a_medicao_achou(medido):
    tipos, abrangencias, esferas = set(), set(), set()
    for cadastro, dados in medido["arquivos"].items():
        assert tuple(dados["colunas"]) == s.CABECALHO[cadastro] and dados["csv"] == f'{dados["data_de_referencia"].replace("-", "")}_{cadastro}.csv'
        assert (dados["separador"], dados["e_utf8"], dados["bytes_de_0x80_a_0x9f"]) == (";", False, 0) and dados["bytes_do_csv"] < s.LIMITE_ABERTO
        de_cnpj = dados["so_cnpj_valido"]
        tipos |= set(de_cnpj["por_tipo_de_sancao"])
        abrangencias |= set(de_cnpj["por_abrangencia"])
        esferas |= set(de_cnpj["por_esfera_do_orgao"]) - {"vazio"}
        contagem = medido["leitura_do_modulo"]["contagem"][cadastro]
        assert contagem[s.LIDAS] == dados["linhas"] and contagem[s.FIRMA_INDIVIDUAL] == de_cnpj["firma_individual_na_razao_social"]
        assert contagem[s.LIDAS] - contagem[s.PESSOA_FISICA] - contagem[s.SEM_CNPJ_VALIDO] == de_cnpj["linhas"]
    # "Demissão" só aparece em linha de pessoa física.
    assert tipos == s.TIPOS_DE_SANCAO - {"Demissão"} and abrangencias == s.ABRANGENCIAS and esferas == s.ESFERAS


def test_as_contas_do_resultado_fecham(medido):
    cruzamento = medido["cruzamento"]
    assert cruzamento["registros_com_nome"] + cruzamento["registros_sem_nome_nao_procurados"] == cruzamento["registros"]
    pares = {situacao: conta["pares_de_registro_e_sancao"] for situacao, conta in cruzamento["por_situacao"].items()}
    assert sum(pares.values()) == sum(cruzamento["pares_por_cadastro_e_situacao"].values()) and set(pares) == set(s.SITUACOES)
    assert pares[s.VIGENTE] + pares[s.SEM_DATA_FIM] == sum(linha["pares"] for linha in cruzamento["vigentes_e_sem_data_fim"])
    assert pares[s.VIGENTE] == sum(sum(conta.values()) for conta in cruzamento["vigentes_orgao_que_comprou_contra_o_que_sancionou"].values())


def test_o_resultado_nao_identifica_ninguem():
    texto = re.sub(r"[0-9a-f]{64}", "", RESULTADO.read_text(encoding="utf-8"))
    assert not s._CPF_NO_TEXTO.search(texto) and not re.search(r"[0-9]{14}|[0-9]{2}\.[0-9]{3}\.[0-9]{3}", texto)
    assert not re.search(r"\b(?:LTDA|S/A|S\.A|EIRELI|EPP)\b", texto) and b"\r" not in RESULTADO.read_bytes()


def pagina(cadastro: str, dia=("2026", "12", "24")) -> bytes:
    ano, mes, numero = dia
    return f'arquivos.push({{"ano" : "{ano}", "mes" : "{mes}", "dia" : "{numero}", "origem" :  "{cadastro}"}});'.encode()


def test_data_do_arquivo_sai_da_pagina():
    assert m21.data_na_pagina(pagina("CEIS").decode(), "CEIS") == "20261224"
    for texto in ("", pagina("CNEP").decode(), (pagina("CEIS") + pagina("CEIS", ("2026", "12", "23"))).decode()):
        with pytest.raises(ref.ReferenciaInvalida, match="data"):
            m21.data_na_pagina(texto, "CEIS")


def portal(pasta: Path, chamadas: list) -> Coletor:
    """O portal como ele responde: a página, o redirecionamento para a CGU e a recusa das páginas de apoio."""
    arquivos = {cadastro: arquivo(pasta, [linha(cadastro=cadastro), pessoa_fisica(cadastro=cadastro)], cadastro).read_bytes()
                for cadastro in s.CADASTROS}

    def fluxo(url, *_):
        chamadas.append(url)
        if url in m21.DE_APOIO.values():
            return 405, {}, iter(()), lambda: None
        for cadastro, endereco in m21.PAGINAS.items():
            if url == endereco:
                return 200, {}, iter([pagina(cadastro)]), lambda: None
            destino = f"https://dadosabertos-download.cgu.gov.br/PortalDaTransparencia/saida/{cadastro.lower()}/20261224_{cadastro}.zip"
            if url == f"{endereco}/20261224":
                return 302, {"Location": destino}, iter(()), lambda: None
            if url == destino:
                return 200, {"Content-Length": str(len(arquivos[cadastro]))}, iter([arquivos[cadastro]]), lambda: None
        raise AssertionError(f"Pedido inesperado: {url}")
    return Coletor(carregar_catalogo(), pasta / "cache", None, lambda _: None, lambda: 0.0, fluxo)


def test_baixar_segue_so_para_a_cgu_e_nao_repete_pedido(tmp_path, capsys):
    chamadas, pasta = [], tmp_path / "sancoes"
    coletor = portal(tmp_path, chamadas)
    m21.baixar(pasta, coletor)
    assert len(chamadas) == 2 * 3 + 3 and capsys.readouterr().err.count("respondeu 405") == 3
    assert sorted(ref.ler_manifesto(pasta)) == ["20261224_CEIS.zip", "20261224_CNEP.zip", "paginas/ceis.html", "paginas/cnep.html"]
    m21.baixar(pasta, coletor)
    assert len(chamadas) == 9  # nem a recusa é pedida de novo
    vistas = m21.chamadas(coletor, m21.DE_APOIO.values())
    assert {linha["status"] for linha in vistas.values()} == {405} and len(vistas) == 3
    assert len(s.montar(pasta, ["20261224_CEIS.zip", "20261224_CNEP.zip"]).sancoes) == 2


def test_medir_sem_os_arquivos_para_antes_de_ler_o_cache(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(m21.gerar, "entrada", lambda: pytest.fail("leu o cache"))
    assert m21.main(["medir", "--pasta", str(tmp_path)]) == 1 and "rode o passo baixar" in capsys.readouterr().err


def test_descricao_dos_arquivos_em_contagens(tmp_path):
    linhas = [linha(1), linha(2), linha(3, documento=INDUSTRIA, **{"DATA FINAL SANÇÃO": "31/12/2099", "NÚMERO DO PROCESSO": ficticio.CPF}),
              linha(4, **{"DATA FINAL SANÇÃO": "", "ESFERA ÓRGÃO SANCIONADOR": "", "UF ÓRGÃO SANCIONADOR": ""}), pessoa_fisica(),
              linha(6, documento="1234567", **{"TIPO DE PESSOA": ""}), linha(7, documento=CNPJ_ERRADO), linha(8, **{"CATEGORIA DA SANÇÃO": SEGREDO})]
    caminho = arquivo(tmp_path, linhas)
    dados = m21.descrever_linhas(caminho)
    assert dados["linhas"] == 8 and dados["documento_por_forma"] == {
        "CNPJ válido, tipo de pessoa J": 5, "11 dígitos, sem máscara, tipo de pessoa F": 1, "14 dígitos com verificador errado, tipo de pessoa J": 1,
        "7 posições, tipo de pessoa vazio": 1}
    de_cnpj = dados["so_cnpj_valido"]
    assert (de_cnpj["cnpjs_distintos"], de_cnpj["cnpjs_com_mais_de_uma"], de_cnpj["linhas_repetidas_com_outro_codigo"]) == (2, 1, 1)
    fim = de_cnpj["data_final"]
    assert (fim["ausente"], fim["ja_passada_na_data_do_arquivo"], fim["em_2099"], fim["parcela_ja_passada"]) == (1, 3, 1, 0.75)
    assert de_cnpj["por_tipo_de_sancao"][m21.FORA_DA_LISTA] == 1 and de_cnpj["por_esfera_do_orgao"] == {"MUNICIPAL": 4, "vazio": 1}
    assert de_cnpj["linhas_com_11_digitos_no_formato_de_cpf_por_coluna"] == {"NÚMERO DO PROCESSO": 1}
    assert "SECRETA" not in json.dumps(dados, ensure_ascii=False) and ficticio.CPF not in json.dumps(dados)
    assert m21.descrever_bytes(caminho)["fim_de_linha"] == "CRLF" and m21.descrever_bytes(caminho)["e_utf8"] is False


@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_descricao_dos_bytes_recusa_outro_metodo_sem_abrir(tmp_path, monkeypatch, metodo, estragado):
    caminho = arquivo(tmp_path, [linha(), pessoa_fisica()])
    caminho.write_bytes(recomprimir(caminho.read_bytes(), metodo, estragado))
    conferir_recusa(monkeypatch, lambda: m21.descrever_bytes(caminho), m21.MedicaoParada, "^20261224_CEIS.zip: não é um zip íntegro$",
                    [SEGREDO, ficticio.CPF])


def test_cnpj_escrito_de_dois_jeitos_e_um_so(tmp_path):
    pontuados = [f"{cnpj[:2]}.{cnpj[2:5]}.{cnpj[5:8]}/{cnpj[8:12]}-{cnpj[12:]}" for cnpj in (DISTRIBUIDORA, ficticio.cnpj("334445560001"))]
    dados = m21.descrever_linhas(arquivo(tmp_path, [linha(n, documento=documento) for n, documento in enumerate([DISTRIBUIDORA, *pontuados], 1)]))
    de_cnpj = dados["so_cnpj_valido"]
    # As duas raízes só diferem no último algarismo, que a pontuação empurraria para fora das oito primeiras posições.
    assert (de_cnpj["linhas"], de_cnpj["cnpjs_distintos"], de_cnpj["cnpjs_basicos_distintos"], de_cnpj["cnpjs_com_mais_de_uma"]) == (3, 2, 2, 1)


def test_descricao_do_cruzamento(tmp_path):
    outra = ficticio.cnpj(f"{INDUSTRIA[:8]}0002")
    da_serie = serie(tmp_path, linha(1), linha(2, documento=outra), do_cnep=[multa(3)])
    linhas = [compra(1), compra(2, esfera="F"), compra(3, data="2026-12-01", uf="SP"), compra(4, data="2024-01-01"), compra(5, documento=INDUSTRIA),
              compra(6, p.MEI, None), compra(7, data=None)]
    dados = m21.descrever_cruzamento(linhas, da_serie)
    assert (dados["registros"], dados["registros_com_nome"], dados["registros_sem_nome_nao_procurados"]) == (7, 6, 1)
    assert (dados["fornecedores_com_nome"], dados["fornecedores_com_registro_nos_cadastros"]) == (2, 1)
    assert {situacao: conta["pares_de_registro_e_sancao"] for situacao, conta in dados["por_situacao"].items()} == {
        s.VIGENTE: 2, s.ANTERIOR: 1, s.POSTERIOR: 2, s.SEM_DATA_FIM: 3, s.SEM_DATA_DA_COMPRA: 2}
    assert dados["vigentes_limitadas_a_uma_esfera_que_nao_e_a_de_quem_comprou"] == 1
    assert dados["vigentes_orgao_que_comprou_contra_o_que_sancionou"] == {
        "No órgão sancionador": {"mesma esfera, mesma UF": 1, "outra esfera, mesma UF": 1}}
    assert dados["sancao_so_de_outra_filial"] == {"fornecedores": 1, "fornecedores_sem_sancao_no_proprio_cnpj": 1, "registros": 1,
                                                  "pares_por_situacao": {s.VIGENTE: 1}}
    assert not any(cnpj[:8] in json.dumps(dados) for cnpj in (DISTRIBUIDORA, INDUSTRIA))


# ---------- concentração ----------

def test_faixa_do_maior_num_caso_que_da_para_conferir_na_mao():
    """Dez registros: 2 de um visível, 1 de outro e 7 sem nome, em duas classes, de 3 e de 1 fornecedores."""
    faixa = m21.faixa_do_maior(Counter({1: 2, 2: 1}), {p.UMA_PESSOA: Counter({3: 3, 4: 1, 5: 1}), p.MEI: Counter({6: 2})})
    assert faixa["sobre_os_visiveis"] == pytest.approx(2 / 3) and faixa["sobre_todos"] == 0.2
    assert faixa["de_verdade"] == 0.3 and faixa["maior_e_sem_nome"] and faixa["parcela_sem_nome"] == 0.7
    assert (faixa["minimo"], faixa["maximo"]) == (0.2, 0.7)  # um registro por fornecedor, ou os sete de um só
    assert (faixa["minimo_com_distintos"], faixa["maximo_com_distintos"]) == (0.2, 0.3)  # 5 registros de 3: de 2 a 3


def test_faixa_sem_visivel_e_sem_mascarado():
    so_sem_nome = m21.faixa_do_maior(Counter(), {p.MEI: Counter({1: 4})})
    assert (so_sem_nome["sobre_os_visiveis"], so_sem_nome["minimo"], so_sem_nome["maximo"]) == (None, 0.0, 1.0)
    assert so_sem_nome["minimo_com_distintos"] == 1.0
    assert m21.faixa_do_maior(Counter(), {p.MEI: Counter({1: 4})}, 1)["minimo"] == 0.25  # por registros, o maior tem ao menos um
    assert m21.faixa_do_maior(Counter({1: 3, 2: 1}), {}, 1)["minimo"] == 0.75
    so_visivel = m21.faixa_do_maior(Counter({1: 3, 2: 1}), {})
    assert so_visivel["minimo"] == so_visivel["maximo"] == so_visivel["de_verdade"] == 0.75 and not so_visivel["maior_e_sem_nome"]


def test_a_fatia_de_verdade_nunca_sai_da_faixa():
    sorteio = random.Random(20261113)
    for _ in range(3000):
        def grupo(primeiro, maximo):
            return Counter({primeiro + n: sorteio.randint(1, 30) for n in range(sorteio.randint(0, maximo))})
        visiveis, sem_nome = grupo(0, 4), {classe: grupo(100 * n, 5) for n, classe in enumerate(p.MASCARADOS[:3], 1)}
        if sum(visiveis.values()) + sum(sum(classe.values()) for classe in sem_nome.values()):
            faixa = m21.faixa_do_maior(visiveis, sem_nome, 1)
            m21._conferir_faixa(faixa, True)
            assert faixa["minimo"] <= faixa["minimo_com_distintos"] and faixa["maximo_com_distintos"] <= faixa["maximo"]
    with pytest.raises(m21.MedicaoParada):
        m21._conferir_faixa({**faixa, "de_verdade": 1.5}, True)


@pytest.mark.parametrize("quantidade", [None, 0.0, -1.0])
def test_grupo_com_quantidade_desconhecida_sai_da_conta_por_valor(quantidade):
    """Um visível com valor e 19 sem nome sem ele: sobraria só o visível, com fatia de 100%, e isso seria falso."""
    def grupo(codigo, dos_sem_nome):
        return [{"registro": 100 * codigo + n, "codigo": codigo, "unidade": "UN", "capacidade": 0.0, "criterio": precos.PRECO_UNITARIO, "preco": 10.0,
                 "quantidade": dos_sem_nome if n else 1.0, "fornecedor_classe": p.MEI if n else p.PESSOA_JURIDICA} for n in range(20)]
    linhas = [*grupo(1, quantidade), *grupo(2, 1.0)]
    dados = m21.medir_concentracao(linhas, {item["registro"]: item["registro"] for item in linhas})
    assert dados["por_numero_de_registros"]["grupos"] == 2
    por_valor = dados["por_valor"]
    assert (por_valor["grupos"], por_valor["grupos_fora_por_ter_registro_sem_quantidade"]) == (1, 1)
    assert por_valor["maior_de_verdade"]["maximo"] == 0.05
    so_o_incompleto = m21.medir_concentracao(linhas[:20], {item["registro"]: item["registro"] for item in linhas})["por_valor"]
    assert (so_o_incompleto["grupos"], so_o_incompleto["maior_de_verdade"]) == (0, None)


def test_concentracao_usa_so_o_numero_de_ordem_do_fornecedor():
    linhas = linhas_da_carga(ficticio.cadastro())
    registros = precos.juntar(ficticio.carga().lotes)["registros"]
    de_registro = fornecedores.identificar(registros, ficticio.cadastro()).de_registro
    dados = m21.medir_concentracao(linhas, de_registro)
    por_registro = dados["por_numero_de_registros"]
    # Um grupo só tem 20 preços ou mais: o do código 100. A distribuidora é a maior, e os sem nome são 14 registros.
    comparaveis = [item for item in linhas if precos.comparavel(item) and item["codigo"] == 100]
    da_maior = sum(1 for item in comparaveis if item["fornecedor_documento"] == DISTRIBUIDORA)
    assert dados["registros_nos_grupos"] == len(comparaveis) and por_registro["grupos"] == dados["por_valor"]["grupos"] == 1
    fatia = round(da_maior / len(comparaveis), 4)
    assert por_registro["maior_de_verdade"]["mediana"] == fatia == por_registro["maior_visivel_sobre_todos"]["mediana"]
    assert por_registro["grupos_em_que_o_maior_nao_tem_nome"] == 0
    assert por_registro["faixa_so_com_o_total_sem_nome"]["grupos_em_que_o_maior_visivel_e_com_certeza_o_maior"] == 1
    assert "faixa_com_os_distintos_que_o_site_publica" not in dados["por_valor"]


def test_resultado_com_nome_ou_documento_de_sancionado_nao_e_gravado(tmp_path):
    caminhos = [arquivo(tmp_path, [linha(), pessoa_fisica()])]
    m21.conferir_sem_sancionados('{"contagem": 3, "tipo": "Suspensão"}', caminhos)
    pontuado = f"{DISTRIBUIDORA[:2]}.{DISTRIBUIDORA[2:5]}.{DISTRIBUIDORA[5:8]}/{DISTRIBUIDORA[8:12]}-{DISTRIBUIDORA[12:]}"
    for vazado in (SEGREDO.lower(), ficticio.CPF, CPF_FORMATADO, DISTRIBUIDORA, pontuado, "distribuidora modelo ltda"):
        with pytest.raises(m21.MedicaoParada) as erro:
            m21.conferir_sem_sancionados(f'{{"x": "{vazado}"}}', caminhos)
        assert vazado not in str(erro.value)


@pytest.mark.parametrize("molde", ["{}", "https://exemplo.org/2026/{}/x", "2026/{}", "{}/2026", "A-{}-B", "x.{}.y", "CNPJ{}", "CNPJ {}.",
                                   "a_{}_b", "({})"])
def test_documento_no_meio_de_outro_texto_tambem_e_achado(tmp_path, molde):
    com_letra = ficticio.cnpj("12ABC34501DE")
    caminhos = [arquivo(tmp_path, [linha(1), linha(2, documento=com_letra), pessoa_fisica()])]
    for documento in (DISTRIBUIDORA, com_letra, ficticio.CPF):
        pontuado = CPF_FORMATADO if documento == ficticio.CPF else (
            f"{documento[:2]}.{documento[2:5]}.{documento[5:8]}/{documento[8:12]}-{documento[12:]}")
        for escrito in (documento, pontuado):
            if molde == "CNPJ{}" and escrito == com_letra:
                continue  # letras coladas a um CNPJ que tem letras: não dá para saber onde ele começa
            with pytest.raises(m21.MedicaoParada):
                m21.conferir_sem_sancionados(json.dumps({"x": molde.format(escrito)}), caminhos)
    m21.conferir_sem_sancionados(json.dumps({"x": molde.format("2026-12-24"), "sha256": "a1" * 32}), caminhos)


@pytest.mark.parametrize("escrito", [f"{DISTRIBUIDORA[:8]}/{DISTRIBUIDORA[8:]}", f"{DISTRIBUIDORA[:12]}-{DISTRIBUIDORA[12:]}",
                                     f"{ficticio.CPF[:9]}-{ficticio.CPF[9:]}"])
def test_documento_com_pontuacao_incomum(tmp_path, escrito):
    with pytest.raises(m21.MedicaoParada):
        m21.conferir_sem_sancionados(json.dumps({"x": f"processo {escrito}, de 2026"}), [arquivo(tmp_path, [linha(), pessoa_fisica()])])


def test_modulo_so_usa_biblioteca_padrao_e_o_proprio_projeto():
    importados = set(re.findall(r"^(?:from|import) (\w+)", Path(s.__file__).read_text(encoding="utf-8"), re.M))
    assert importados <= {"__future__", "csv", "hashlib", "io", "json", "re", "zipfile", "zlib", "collections", "contextlib", "dataclasses",
                          "datetime", "functools", "pathlib", "typing", "investigacao", "observatorio"}
    assert not hasattr(exportar, "sancoes")  # nada do site usa o módulo nesta etapa
