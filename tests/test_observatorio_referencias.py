"""Preços de referência da ANP e da CMED: contratos, agregação, limites, comparação e a medição 20. Sem rede, com dados fictícios."""
import csv
import hashlib
import io
import json
import lzma
import math
import os
import random
import traceback
import tracemalloc
import zipfile
from dataclasses import replace
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

import pytest

from investigacao import m20_referencias as m20
from investigacao.coleta import Coletor
from investigacao.comum import PASTA_DADOS, em_pasta_versionada
from observatorio import licitacon
from observatorio import referencias as ref
from tests.compressao import FORA_DO_CONTRATO, conferir_recusa, recomprimir

# ---------- fábricas ----------

POSTO = " 11.222.333/0001-81"


def linha_da_anp(produto="GASOLINA", uf="PA", dia="10/11/2026", preco="6,49", unidade="R$ / litro", posto=POSTO, **campos) -> dict:
    return {**dict.fromkeys(ref.CABECALHO_DA_ANP, ""), "Regiao - Sigla": "N", "Estado - Sigla": uf, "Municipio": "BELEM",
            "Revenda": "POSTO SEGREDO LTDA",
            "CNPJ da Revenda": posto, "Nome da Rua": "RUA SEGREDO", "Cep": "66000-000", "Produto": produto, "Data da Coleta": dia,
            "Valor de Venda": preco,
            "Unidade de Medida": unidade, "Bandeira": "BRANCA", **campos}


def csv_da_anp(linhas, cabecalho=ref.CABECALHO_DA_ANP, codificacao="utf-8-sig") -> bytes:
    saida = io.StringIO(newline="")
    escritor = csv.writer(saida, delimiter=";", lineterminator="\r\n")
    escritor.writerow(cabecalho)
    escritor.writerows([linha.get(coluna, "") for coluna in cabecalho] for linha in linhas)
    return saida.getvalue().encode(codificacao)


def arquivo(pasta, linhas, nome="mes.csv", **opcoes):
    (pasta / nome).write_bytes(csv_da_anp(linhas, **opcoes))
    return pasta / nome


def posto(numero: int) -> str:
    return f"44555666{numero:04d}81"


def letra(posicao: int) -> str:
    return (chr(64 + posicao // 26) if posicao // 26 else "") + chr(65 + posicao % 26)


def folha(linhas, textos: list[str] | None) -> str:
    """XML de uma aba. Com `textos`, as células apontam para a lista de textos comuns; sem, trazem o texto dentro."""
    partes = []
    for numero, linha in enumerate(linhas, 1):
        celulas = []
        for posicao, valor in enumerate(linha):
            if valor is None:
                continue
            onde = f'r="{letra(posicao)}{numero}"'
            if isinstance(valor, (int, float)):
                celulas.append(f"<c {onde}><v>{valor}</v></c>")
            elif textos is None:
                celulas.append(f'<c {onde} t="inlineStr"><is><t>{escape(valor)}</t></is></c>')
            else:
                textos.append(valor)
                celulas.append(f'<c {onde} t="s"><v>{len(textos) - 1}</v></c>')
        partes.append(f'<row r="{numero}">{"".join(celulas)}</row>')
    return f'<?xml version="1.0"?><worksheet xmlns="{ref._FOLHA[1:-1]}"><sheetData>{"".join(partes)}</sheetData></worksheet>'


def xlsx(caminho, abas: dict[str, list[list]], comuns=True, trocar=None):
    textos = [] if comuns else None
    membros, folhas, relacoes = {}, [], []
    for numero, (nome, linhas) in enumerate(abas.items(), 1):
        membros[f"xl/worksheets/sheet{numero}.xml"] = folha(linhas, textos)
        folhas.append(f'<sheet name="{escape(nome)}" sheetId="{numero}" r:id="rId{numero}"/>')
        relacoes.append(f'<Relationship Id="rId{numero}" Target="worksheets/sheet{numero}.xml"/>')
    membros["xl/workbook.xml"] = (f'<workbook xmlns="{ref._FOLHA[1:-1]}" xmlns:r="{ref._RELACAO[1:-1]}">'
                                  f'<sheets>{"".join(folhas)}</sheets></workbook>')
    membros["xl/_rels/workbook.xml.rels"] = f'<Relationships xmlns="{ref._PACOTE[1:-1]}">{"".join(relacoes)}</Relationships>'
    if comuns:
        membros["xl/sharedStrings.xml"] = f'<sst xmlns="{ref._FOLHA[1:-1]}">{"".join(f"<si><t>{escape(texto)}</t></si>" for texto in textos)}</sst>'
    membros.update(trocar or {})
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as pacote:
        for nome, conteudo in membros.items():
            pacote.writestr(nome, conteudo)
    return caminho


def adulterar(caminho, membro: str, dados: bytes = b"", sinais: int = 0, metodo: int | None = None):
    """Estraga um membro do zip: `dados` cobre o começo do conteúdo compactado; `sinais` e `metodo` mudam os dois cabeçalhos dele."""
    with zipfile.ZipFile(caminho) as pacote:
        local = pacote.getinfo(membro).header_offset
    corpo = bytearray(caminho.read_bytes())
    nome = membro.encode()
    central = corpo.rindex(nome) - 46  # o diretório central vem depois de todo o conteúdo
    for posicao in (local + 6, central + 8):
        corpo[posicao] |= sinais
        if metodo is not None:
            corpo[posicao + 2:posicao + 4] = metodo.to_bytes(2, "little")
    inicio = local + 30 + len(nome)
    corpo[inicio:inicio + len(dados)] = dados
    caminho.write_bytes(corpo)
    return caminho


def recusa_limpa(erro) -> bool:
    """A recusa não mostra conteúdo do arquivo, nem na mensagem nem no erro de origem."""
    return erro.value.__cause__ is None and "SEGREDO" not in "".join(traceback.format_exception(erro.value, limit=0))


BLOCO_INVALIDO = bytes([0xFF]) * 8 # tipo de bloco que o deflate não tem
METODO_DESCONHECIDO = 99


def titulo_do_preco(familia: str, aliquota: str) -> str:
    """Com os espaços desiguais da fonte: "PF 0%", "PMVG 0 %", "PF 12 %  ALC"."""
    if aliquota == ref.SEM_IMPOSTOS:
        return f"{familia} Sem Impostos"
    if (familia, aliquota) == ("PF", "0%"):
        return "PF 0%"
    return f"{familia} {aliquota.replace('%', ' %').replace(' ALC', '  ALC')}"


PRECOS = [titulo_do_preco(familia, aliquota) for familia in ("PF", "PMVG") for aliquota in ref.ALIQUOTAS]
COLUNAS = [*ref.COLUNAS_DA_CMED[:10], *PRECOS, *ref.COLUNAS_DA_CMED[10:], "COMERCIALIZAÇÃO 2025", "DESTINAÇÃO COMERCIAL\xa0"]


def remedio(numero=1, pf=100.0, **campos) -> dict:
    """A coluna PMVG vem menor que o PF em toda linha, como na fonte, mesmo sem CAP. O preço cresce um pouco a cada alíquota."""
    linha = {"SUBSTÂNCIA": "PRINCIPIO EXEMPLO", "CÓDIGO GGREM": f"{numero:015d}", "REGISTRO": f"{numero:013d}", "EAN 1": "7891234567895",
             "EAN 2": "    -     ", "EAN 3": "    -     ", "PRODUTO": "EXEMPLAX", "APRESENTAÇÃO": "500 MG COM CT BL AL PLAS X 20",
             "TIPO DE PRODUTO (STATUS DO PRODUTO)": "Genérico", "REGIME DE PREÇO": "Regulado", "RESTRIÇÃO HOSPITALAR": "Não", "CAP": "Não",
             "CONFAZ 87": "Não", "ICMS 0%": "Não", "ANÁLISE RECURSAL": None, "COMERCIALIZAÇÃO 2025": "Sim"}
    for posicao, aliquota in enumerate(ref.ALIQUOTAS):
        for familia, fator in (("PF", 1.0), ("PMVG", 0.8)):
            linha[titulo_do_preco(familia, aliquota)] = f"{(pf + posicao) * fator:.2f}".replace(".", ",")
    return {**linha, **campos}


def lista_da_cmed(caminho, remedios, colunas=COLUNAS, publicada="Publicada em 24/12/2026 17h30min.", aba=ref.ABA_DA_LISTA, **opcoes):
    cabecalho = [["Secretaria Executiva - CMED"], ["LISTA DE PREÇOS"], [publicada], ["Notas"]]
    lista = [colunas, *([linha.get(coluna) for coluna in colunas] for linha in remedios)]
    return xlsx(caminho, {ref.ABA_DO_CABECALHO: cabecalho, aba: lista}, **opcoes)


# ---------- ANP: leitura ----------

def test_le_a_coleta_e_descarta_o_que_identifica_o_posto(tmp_path):
    coleta, = ref.ler_anp([arquivo(tmp_path, [linha_da_anp()])])
    assert coleta == ref.Coleta("GASOLINA", "PA", "BELEM", date(2026, 11, 10), 6.49, "litro", 0)
    assert not any(palavra in repr(coleta) for palavra in ("SEGREDO", "11222333", "11.222", "66000"))


@pytest.mark.parametrize("texto,valor", [
    ("6,49", 6.49), ("6,5", 6.5), ("6", 6.0), ("119,99", 119.99), ("1.234,56", 1234.56), (" 7,00 ", 7.0), ("2,899", 2.899)])
def test_virgula_decimal(tmp_path, texto, valor):
    assert next(ref.ler_anp([arquivo(tmp_path, [linha_da_anp(preco=texto)])])).preco == valor


@pytest.mark.parametrize("texto", ["", "-", "0", "0,00", "-6,49", "6.49", "6,4,9", "R$ 6,49", "nan", "inf", "1e3", "6 ,49", "٦,٤٩", "12.34,5"])
def test_preco_invalido_e_recusado(tmp_path, texto):
    with pytest.raises(ref.ReferenciaInvalida, match="linha 2: o preço não é um número maior que zero"):
        list(ref.ler_anp([arquivo(tmp_path, [linha_da_anp(preco=texto)])]))


@pytest.mark.parametrize("campos,motivo", [
    ({"produto": "QUEROSENE"}, "produto ou UF"), ({"produto": "gasolina"}, "produto ou UF"), ({"uf": "XX"}, "produto ou UF"),
    ({"uf": ""}, "produto ou UF"),
    ({"unidade": "R$ / galão"}, "unidade"), ({"unidade": ""}, "unidade"), ({"unidade": "R$ / m³"}, "unidade"), ({"produto": "GLP"}, "unidade"),
    ({"dia": "2026-11-10"}, "data"), ({"dia": "31/02/2026"}, "data"), ({"dia": ""}, "data"), ({"posto": ""}, "CNPJ"), ({"posto": "123"}, "CNPJ")])
def test_linha_fora_do_contrato_para_sem_mostrar_o_posto(tmp_path, campos, motivo):
    with pytest.raises(ref.ReferenciaInvalida, match=f"linha 3.*{motivo}") as erro:
        list(ref.ler_anp([arquivo(tmp_path, [linha_da_anp(), linha_da_anp(**{"dia": "11/11/2026", **campos})])]))
    assert "SEGREDO" not in str(erro.value) and erro.value.__cause__ is None and erro.value.__suppress_context__


def test_unidade_escrita_de_dois_jeitos_e_a_mesma(tmp_path):
    linhas = [linha_da_anp("GNV", unidade=unidade, dia=dia) for unidade, dia in (("R$ / m³", "10/11/2026"), ("R$ / m3", "11/11/2026"))]
    assert {coleta.unidade for coleta in ref.ler_anp([arquivo(tmp_path, linhas)])} == {"m³"}


@pytest.mark.parametrize("cabecalho", [ref.CABECALHO_DA_ANP[:-1], ref.CABECALHO_DA_ANP[::-1], (*ref.CABECALHO_DA_ANP, "Nova"), ("a", "b")])
def test_cabecalho_diferente_e_recusado(tmp_path, cabecalho):
    with pytest.raises(ref.ReferenciaInvalida, match="cabeçalho"):
        list(ref.ler_anp([arquivo(tmp_path, [linha_da_anp()], cabecalho=cabecalho)]))


def test_coluna_a_mais_numa_linha_e_recusada(tmp_path):
    caminho = arquivo(tmp_path, [linha_da_anp()])
    caminho.write_bytes(caminho.read_bytes().replace(b"BRANCA", b"BRANCA;sobra"))
    with pytest.raises(ref.ReferenciaInvalida, match="linha 2: número de colunas"):
        list(ref.ler_anp([caminho]))


def test_linha_so_de_separadores_e_pulada_e_a_quase_vazia_nao(tmp_path):
    """Um semestre publicado termina com milhares delas. Linha com um campo só preenchido é outra coisa, e para a leitura."""
    caminho = arquivo(tmp_path, [linha_da_anp(), {}, {}, linha_da_anp(dia="17/11/2026")])
    assert len(list(ref.ler_anp([caminho]))) == 2
    with pytest.raises(ref.ReferenciaInvalida, match="mes.csv, linha 3: produto ou UF"):
        list(ref.ler_anp([arquivo(tmp_path, [linha_da_anp(), {"Municipio": "BELEM"}])]))


@pytest.mark.parametrize("conteudo", [b"", csv_da_anp([linha_da_anp(Municipio="BELÉM")], codificacao="cp1252"), b"\x00\x01\x02", b'"aberta'])
def test_arquivo_que_nao_e_o_csv_da_anp(tmp_path, conteudo):
    (tmp_path / "x.csv").write_bytes(conteudo)
    with pytest.raises(ref.ReferenciaInvalida):
        list(ref.ler_anp([tmp_path / "x.csv"]))
    with pytest.raises(ref.ReferenciaInvalida, match="não pôde ser lido"):
        list(ref.ler_anp([tmp_path / "nada.csv"]))


def test_semestre_vem_num_zip_de_um_csv_so(tmp_path):
    dados = csv_da_anp([linha_da_anp()])
    for nome, membros in (("um.zip", {"Preços.csv": dados}), ("dois.zip", {"a.csv": dados, "b.csv": dados}), ("outro.zip", {"a.txt": dados})):
        with zipfile.ZipFile(tmp_path / nome, "w") as pacote:
            for membro, conteudo in membros.items():
                pacote.writestr(membro, conteudo)
    assert len(list(ref.ler_anp([tmp_path / "um.zip"]))) == 1
    for nome in ("dois.zip", "outro.zip"):
        with pytest.raises(ref.ReferenciaInvalida, match="um CSV só"):
            list(ref.ler_anp([tmp_path / nome]))


def gravar_anp(caminho, corpo: bytes):
    """O CSV solto ou dentro de um zip, conforme a extensão."""
    if caminho.suffix != ".zip":
        caminho.write_bytes(corpo)
        return caminho
    with zipfile.ZipFile(caminho, "w", zipfile.ZIP_DEFLATED) as pacote:
        pacote.writestr("precos.csv", corpo)
    return caminho


@pytest.mark.parametrize("estrago", [{"dados": BLOCO_INVALIDO}, {"metodo": METODO_DESCONHECIDO}])
def test_zip_da_anp_corrompido_e_recusado(tmp_path, estrago):
    caminho = adulterar(gravar_anp(tmp_path / "semestre.zip", csv_da_anp([linha_da_anp()])), "precos.csv", **estrago)
    with pytest.raises(ref.ReferenciaInvalida, match="não é um zip íntegro") as erro:
        list(ref.ler_anp([caminho]))
    assert recusa_limpa(erro)


def test_o_lzma_estragado_dos_testes_levanta_o_erro_que_nao_pode_escapar():
    saida = io.BytesIO()
    with zipfile.ZipFile(saida, "w") as pacote:
        pacote.writestr("a.csv", b"SEGREDO" * 100)
    with zipfile.ZipFile(io.BytesIO(recomprimir(saida.getvalue(), zipfile.ZIP_LZMA, estragado=True))) as pacote, pytest.raises(lzma.LZMAError):
        pacote.read("a.csv")


@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_zip_da_anp_em_outro_metodo_e_recusado_sem_abrir(tmp_path, monkeypatch, metodo, estragado):
    caminho = gravar_anp(tmp_path / "semestre.zip", csv_da_anp([linha_da_anp()]))
    caminho.write_bytes(recomprimir(caminho.read_bytes(), metodo, estragado))
    conferir_recusa(monkeypatch, lambda: list(ref.ler_anp([caminho])), ref.ReferenciaInvalida, "^O arquivo da ANP não é um zip íntegro$", ["SEGREDO"])


def test_zip_da_anp_que_acaba_no_meio_da_leitura_e_recusado(tmp_path):
    caminho = tmp_path / "semestre.zip"
    with zipfile.ZipFile(caminho, "w") as pacote:
        pacote.writestr("precos.csv", csv_da_anp([linha_da_anp()] * 10_000))
    with pytest.raises(ref.ReferenciaInvalida, match="não é um zip íntegro") as erro, ref._csv_da_anp(caminho) as linhas:
        next(linhas)
        os.truncate(caminho, 1000)
        list(linhas)
    assert recusa_limpa(erro)


def test_zip_da_anp_com_senha_e_recusado(tmp_path):
    caminho = adulterar(gravar_anp(tmp_path / "semestre.zip", csv_da_anp([linha_da_anp()])), "precos.csv", sinais=1)
    with pytest.raises(ref.ReferenciaInvalida, match="sem senha"):
        list(ref.ler_anp([caminho]))


@pytest.mark.parametrize("nome", ["mes.csv", "semestre.zip"])
def test_linha_sem_quebra_acima_do_teto_para_sem_encher_a_memoria(tmp_path, nome):
    gigante = 30_000_000
    caminho = gravar_anp(tmp_path / nome, csv_da_anp([linha_da_anp()]) + b"SEGREDO" + b"x" * gigante)
    assert caminho.suffix == ".csv" or caminho.stat().st_size < 100_000
    tracemalloc.start()
    try:
        with pytest.raises(ref.ReferenciaInvalida, match=f"^{nome}, linha 3: passa de {licitacon.LIMITE_DA_LINHA} caracteres$") as erro:
            list(ref.ler_anp([caminho]))
        assert tracemalloc.get_traced_memory()[1] < gigante // 3
    finally:
        tracemalloc.stop()
    assert erro.value.__suppress_context__ and "SEGREDO" not in "".join(traceback.format_exception(erro.value, limit=0))


@pytest.mark.parametrize("nome", ["mes.csv", "semestre.zip"])
def test_teto_vale_para_o_cabecalho_e_conta_as_quebras_entre_aspas(tmp_path, nome):
    quebras = b'"\n";' * (licitacon.LIMITE_DA_LINHA // 2)
    for corpo, linha in ((b"x" * (licitacon.LIMITE_DA_LINHA + 1), 1), (csv_da_anp([linha_da_anp()]) + quebras, 3)):
        with pytest.raises(ref.ReferenciaInvalida, match=f"^{nome}, linha {linha}: passa de"):
            list(ref.ler_anp([gravar_anp(tmp_path / nome, corpo)]))


def test_teto_e_por_linha_e_nao_pelo_arquivo(tmp_path, monkeypatch):
    linhas = [linha_da_anp(dia=f"{dia}/11/2026") for dia in range(10, 15)]
    caminho = arquivo(tmp_path, linhas)
    maior = max(map(len, caminho.read_bytes().decode("utf-8-sig").splitlines(keepends=True)))
    monkeypatch.setattr(licitacon, "LIMITE_DA_LINHA", maior)
    assert len(list(ref.ler_anp([caminho]))) == 5
    monkeypatch.setattr(licitacon, "LIMITE_DA_LINHA", maior - 1)
    with pytest.raises(ref.ReferenciaInvalida, match="passa de"):
        list(ref.ler_anp([caminho]))


def test_numero_da_linha_conta_as_quebras_dentro_de_um_campo(tmp_path):
    """É a linha do arquivo, a que um editor mostra, e não a ordem do registro."""
    caminho = arquivo(tmp_path, [linha_da_anp(Bandeira="DUAS\nLINHAS"), linha_da_anp(dia="11/11/2026", preco="-")])
    with pytest.raises(ref.ReferenciaInvalida, match="^mes.csv, linha 4: o preço"):
        list(ref.ler_anp([caminho]))


def test_a_mesma_coleta_nao_conta_duas_vezes(tmp_path):
    """O arquivo do semestre e o do mês trazem as mesmas coletas."""
    semestre = arquivo(tmp_path, [linha_da_anp(), linha_da_anp("ETANOL")], "semestre.csv")
    mes = arquivo(tmp_path, [linha_da_anp(dia="20/11/2026")], "mes.csv")
    outro_produto = arquivo(tmp_path, [linha_da_anp("DIESEL")], "diesel.csv")
    assert len(list(ref.ler_anp([semestre, outro_produto]))) == 3
    with pytest.raises(ref.ReferenciaInvalida, match="outro arquivo já trouxe"):
        list(ref.ler_anp([semestre, mes]))
    with pytest.raises(ref.ReferenciaInvalida, match="já apareceu"):
        list(ref.ler_anp([arquivo(tmp_path, [linha_da_anp(), linha_da_anp(preco="6,59")], "repetido.csv")]))


# ---------- ANP: agregação ----------

def test_agregacao_por_mes_uf_e_produto(tmp_path):
    linhas = [linha_da_anp(preco=preco, posto=posto(n)) for n, preco in enumerate(("6,00", "6,20", "6,40", "6,60", "9,00"))]
    linhas += [linha_da_anp(dia="17/11/2026", preco="6,10", posto=posto(0)), linha_da_anp(uf="SP"), linha_da_anp("ETANOL", preco="4,00")]
    linhas += [linha_da_anp(dia="01/12/2026", preco="7,00")]
    resumos = ref.agregar_anp(ref.ler_anp([arquivo(tmp_path, linhas)]))
    assert list(resumos) == [("2026-11", "PA", "ETANOL"), ("2026-11", "PA", "GASOLINA"), ("2026-11", "SP", "GASOLINA"), ("2026-12", "PA", "GASOLINA")]
    # 6,00 6,10 6,20 6,40 6,60 9,00: seis coletas em cinco postos.
    assert resumos[("2026-11", "PA", "GASOLINA")] == ref.ResumoDaAnp("2026-11", "PA", "GASOLINA", "litro", 6.3, 6.125, 6.55, 6.0, 9.0, 6, 5)


def test_mesmo_posto_com_e_sem_pontuacao(tmp_path):
    """O CNPJ vem de um jeito num semestre e de outro no seguinte."""
    linhas = [linha_da_anp(posto=POSTO), linha_da_anp(posto="11222333000181", dia="11/11/2026")]
    resumo, = ref.agregar_anp(ref.ler_anp([arquivo(tmp_path, linhas)])).values()
    assert (resumo.coletas, resumo.postos) == (2, 1)


# ---------- planilha ----------

@pytest.mark.parametrize("comuns", [True, False])
def test_planilha_com_textos_comuns_e_embutidos(tmp_path, comuns):
    caminho = xlsx(tmp_path / "x.xlsx", {"Primeira": [["a", None, "c & d"], [1.5, "x"]], "Segunda": [["z"]]}, comuns)
    with ref.abrir_planilha(caminho) as planilha:
        assert list(planilha.linhas("Primeira")) == [(1, {"A": "a", "C": "c & d"}), (2, {"A": "1.5", "B": "x"})]
        assert list(planilha.linhas("Segunda")) == [(1, {"A": "z"})]
        with pytest.raises(ref.ReferenciaInvalida, match="aba esperada"):
            next(planilha.linhas("Terceira"))


def test_texto_formatado_em_pedacos_sem_a_leitura_fonetica(tmp_path):
    comuns = f'<sst xmlns="{ref._FOLHA[1:-1]}"><si><r><t>Prin</t></r><r><t>cípio</t></r><rPh><t>fonetica</t></rPh></si></sst>'
    with ref.abrir_planilha(xlsx(tmp_path / "x.xlsx", {"A": [["qualquer"]]}, trocar={"xl/sharedStrings.xml": comuns})) as planilha:
        assert next(planilha.linhas("A")) == (1, {"A": "Princípio"})


@pytest.mark.parametrize("trocar", [
    {"xl/worksheets/sheet1.xml": '<?xml version="1.0"?><!DOCTYPE a [<!ENTITY x "y">]><worksheet/>'},
    {"xl/workbook.xml": '<?xml version="1.0" encoding="UTF-16"?><workbook/>'.encode("utf-16")},
    {"xl/worksheets/sheet1.xml": "<worksheet><sheetData>"}, {"xl/_rels/workbook.xml.rels": "<Relationships/>"},
    {"xl/sharedStrings.xml": f'<sst xmlns="{ref._FOLHA[1:-1]}"/>'}])
def test_planilha_com_xml_perigoso_ou_quebrado_e_recusada(tmp_path, trocar):
    with pytest.raises(ref.ReferenciaInvalida), ref.abrir_planilha(xlsx(tmp_path / "x.xlsx", {"A": [["texto"]]}, trocar=trocar)) as planilha:
        list(planilha.linhas("A"))


@pytest.mark.parametrize("antes", [0, (1 << 20) - 25, 1 << 20])
def test_declaracao_de_tipo_e_achada_em_qualquer_ponto(tmp_path, antes):
    """A leitura é em blocos de 1 MB, e a declaração pode ficar metade em cada um."""
    comuns = f'<?xml version="1.0"?>{" " * antes}<!DOCTYPE sst><sst xmlns="{ref._FOLHA[1:-1]}"><si><t>texto</t></si></sst>'
    with pytest.raises(ref.ReferenciaInvalida, match="declaração de tipo"):
        with ref.abrir_planilha(xlsx(tmp_path / "x.xlsx", {"A": [["texto"]]}, trocar={"xl/sharedStrings.xml": comuns})):
            pass


def test_planilha_que_se_abre_em_tamanho_demais_e_recusada(tmp_path, monkeypatch):
    monkeypatch.setattr(ref, "LIMITE_ABERTO", 100)
    with pytest.raises(ref.ReferenciaInvalida, match="tamanho razoável"), ref.abrir_planilha(xlsx(tmp_path / "x.xlsx", {"A": [["texto"]]})):
        pass


@pytest.mark.parametrize("membro", ["xl/workbook.xml", "xl/sharedStrings.xml", "xl/worksheets/sheet2.xml"])
@pytest.mark.parametrize("estrago", [{"dados": BLOCO_INVALIDO}, {"metodo": METODO_DESCONHECIDO}])
def test_planilha_da_cmed_corrompida_e_recusada(tmp_path, membro, estrago):
    caminho = adulterar(lista_da_cmed(tmp_path / "x.xlsx", [remedio(PRODUTO="SEGREDO")]), membro, **estrago)
    with pytest.raises(ref.ReferenciaInvalida, match="não é uma planilha XLSX válida") as erro:
        ref.ler_cmed(caminho)
    assert recusa_limpa(erro)


@pytest.mark.parametrize("membro", ["xl/workbook.xml", "xl/worksheets/sheet2.xml", None])
@pytest.mark.parametrize("metodo, estragado", FORA_DO_CONTRATO)
def test_planilha_com_membro_em_outro_metodo_e_recusada_sem_abrir(tmp_path, monkeypatch, membro, metodo, estragado):
    caminho = lista_da_cmed(tmp_path / "x.xlsx", [remedio(PRODUTO="SEGREDO")])
    caminho.write_bytes(recomprimir(caminho.read_bytes(), metodo, estragado, membro))
    conferir_recusa(monkeypatch, lambda: ref.ler_cmed(caminho), ref.ReferenciaInvalida, "^O arquivo não é uma planilha XLSX válida$", ["SEGREDO"])


def test_planilha_que_acaba_no_meio_da_leitura_e_recusada(tmp_path):
    enchimento = random.Random(0).randbytes(500_000).hex()  # não cabe no que a abertura do pacote já deixou na memória
    aba = f'<worksheet xmlns="{ref._FOLHA[1:-1]}"><!--{enchimento}--></worksheet>'
    caminho = xlsx(tmp_path / "x.xlsx", {"A": [["texto"]]}, trocar={"xl/worksheets/sheet1.xml": aba})
    with pytest.raises(ref.ReferenciaInvalida, match="não é uma planilha XLSX válida"), ref.abrir_planilha(caminho) as planilha:
        os.truncate(caminho, 1000)
        list(planilha.linhas("A"))


@pytest.mark.parametrize("membro", ["xl/workbook.xml", "xl/worksheets/sheet1.xml", "xl/media/image1.png"])
def test_planilha_com_membro_protegido_por_senha_e_recusada(tmp_path, membro):
    """Vale também para o membro que a leitura não usa: planilha com senha não é a que a fonte publica."""
    caminho = adulterar(xlsx(tmp_path / "x.xlsx", {"A": [["texto"]]}, trocar={"xl/media/image1.png": "imagem"}), membro, sinais=1)
    with pytest.raises(ref.ReferenciaInvalida, match="senha"), ref.abrir_planilha(caminho):
        pass


def ler_aba(caminho, linhas: str) -> list:
    """As linhas de uma aba com este XML. Os textos comuns são "SEGREDO 0" e "SEGREDO 1"."""
    aba = f'<worksheet xmlns="{ref._FOLHA[1:-1]}"><sheetData>{linhas}</sheetData></worksheet>'
    with ref.abrir_planilha(xlsx(caminho, {"A": [["SEGREDO 0", "SEGREDO 1"]]}, trocar={"xl/worksheets/sheet1.xml": aba})) as planilha:
        return list(planilha.linhas("A"))


def test_texto_embutido_sem_conteudo_e_recusado(tmp_path):
    with pytest.raises(ref.ReferenciaInvalida, match="texto embutido"):
        ler_aba(tmp_path / "x.xlsx", '<row r="1"><c r="A1" t="inlineStr"/></row>')


@pytest.mark.parametrize("indice", ["-1", "abc", "2", "1.0", "+1", " 1", "1_0", "١", "1" * 5000])
def test_indice_de_texto_comum_fora_da_lista_e_recusado(tmp_path, indice):
    """Um índice negativo leria o texto de outra célula sem avisar."""
    with pytest.raises(ref.ReferenciaInvalida, match="texto comum") as erro:
        ler_aba(tmp_path / "x.xlsx", f'<row r="1"><c r="A1" t="s"><v>{indice}</v></c></row>')
    assert recusa_limpa(erro) and str(erro.value) == "A planilha aponta para um texto comum que não existe"


@pytest.mark.parametrize("numero", ["abc", "0", "01", "-1", "", "1.0", "١", "1" * 5000])
def test_numero_de_linha_invalido_e_recusado(tmp_path, numero):
    with pytest.raises(ref.ReferenciaInvalida, match="^A planilha tem uma linha com número inválido$"):
        ler_aba(tmp_path / "x.xlsx", f'<row r="{numero}"><c r="A1"><v>1</v></c></row>')


def test_linha_sem_numero_vale_a_posicao_e_a_ultima_do_formato_e_aceita(tmp_path):
    linhas = '<row><c r="A1" t="s"><v>1</v></c></row><row r="1048576"><c r="A1048576" t="s"><v>0</v></c></row>'
    assert ler_aba(tmp_path / "x.xlsx", linhas) == [(1, {"A": "SEGREDO 1"}), (1048576, {"A": "SEGREDO 0"})]


@pytest.mark.parametrize("conteudo,motivo", [(bytes((0xD0, 0xCF, 0x11, 0xE0)) + b"x" * 50, "xls antigo"), (b"texto", "não é uma planilha"),
                                             (b"", "não é uma planilha")])
def test_xls_antigo_e_outros_formatos(tmp_path, conteudo, motivo):
    (tmp_path / "x.xls").write_bytes(conteudo)
    with pytest.raises(ref.ReferenciaInvalida, match=motivo):
        ref.ler_cmed(tmp_path / "x.xls")
    with pytest.raises(ref.ReferenciaInvalida, match="não pôde ser lida"):
        ref.ler_cmed(tmp_path / "nada.xlsx")


# ---------- CMED: leitura ----------

def test_le_a_apresentacao(tmp_path):
    dados = remedio(7, **{"SUBSTÂNCIA": "PRINCIPIO UM;PRINCIPIO DOIS", "EAN 2": "7891234567901", "CAP": "Sim", "ICMS 0%": "Sim",
                          "ANÁLISE RECURSAL": "(AR)", "PF 0%": "101,00*", "PMVG 0 %": "1.080,80*", "PF Sem Impostos": "2.000,00"})
    for aliquota in ref.ALIQUOTAS[1:]:
        dados[titulo_do_preco("PF", aliquota)] = "1.500,00*"
    lista = ref.ler_cmed(lista_da_cmed(tmp_path / "x.xlsx", [dados]))
    item, = lista.apresentacoes
    assert lista.publicada_em == date(2026, 12, 24)
    assert (item.substancias, item.eans, item.regime, item.cap, item.icms_zero, item.confaz_87, item.analise_recursal) == (
        ("PRINCIPIO UM", "PRINCIPIO DOIS"), ("7891234567895", "7891234567901"), "Regulado", True, True, False, "(AR)")
    assert item.pf[:2] == (2000.0, 1500.0) and item.pmvg[1] == 1080.8 and len(item.pf) == len(item.pmvg) == 26
    assert lista.por_ggrem("7".zfill(15)) is item and lista.por_ean("7891234567901") == (item,) and lista.por_ggrem("9") is None


@pytest.mark.parametrize("colunas", [
    [c for c in COLUNAS if c != "CAP"], [c for c in COLUNAS if c != "PF 18 %"], [c for c in COLUNAS if c != "PMVG 23 %  ALC"], [*COLUNAS, "PF 24 %"],
    [*COLUNAS, "PMVG 25 %"], [*COLUNAS, "CAP"], [*COLUNAS, "PF 0 %"], [c.replace("PMVG", "PMC") for c in COLUNAS], []])
def test_coluna_que_falta_sobra_ou_se_repete_para_a_leitura(tmp_path, colunas):
    """Alíquota nova na tabela precisa ser vista por alguém, e não ignorada."""
    with pytest.raises(ref.ReferenciaInvalida, match="coluna"):
        ref.ler_cmed(lista_da_cmed(tmp_path / "x.xlsx", [remedio()], colunas))


def test_lista_ao_consumidor_e_recusada(tmp_path):
    with pytest.raises(ref.ReferenciaInvalida, match="aba esperada"):
        ref.ler_cmed(lista_da_cmed(tmp_path / "x.xlsx", [remedio()], aba="Lista PMC"))


@pytest.mark.parametrize("campos", [
    {"PF 18 %": "0,00"}, {"PF 18 %": None}, {"PMVG 18 %": "-3,00"}, {"PMVG 18 %": "80.5"}, {"PMVG 18 %": "500,00"}, {"CAP": "Talvez"}, {"CAP": None},
    {"REGIME DE PREÇO": "Outro"}, {"CÓDIGO GGREM": "123"}, {"CÓDIGO GGREM": None}, {"APRESENTAÇÃO": None}, {"SUBSTÂNCIA": "    -     "},
    {"EAN 1": "abc"}])
def test_linha_da_cmed_fora_do_contrato(tmp_path, campos):
    with pytest.raises(ref.ReferenciaInvalida, match="linha 3"):
        ref.ler_cmed(lista_da_cmed(tmp_path / "x.xlsx", [remedio(1), remedio(2, **campos)]))


@pytest.mark.parametrize("remedios,publicada", [([], "Publicada em 24/12/2026"), ([remedio(1), remedio(1)], "Publicada em 24/12/2026"),
                                                 ([remedio()], "Sem data"), ([remedio()], "Publicada em 31/02/2026")])
def test_lista_vazia_repetida_ou_sem_data(tmp_path, remedios, publicada):
    with pytest.raises(ref.ReferenciaInvalida):
        ref.ler_cmed(lista_da_cmed(tmp_path / "x.xlsx", remedios, publicada=publicada))


def test_ean_repetido_devolve_todas_as_apresentacoes(tmp_path):
    lista = ref.ler_cmed(lista_da_cmed(tmp_path / "x.xlsx", [remedio(1), remedio(2)]))
    assert len(lista.por_ean("7891234567895")) == 2


# ---------- CMED: limite e unidade ----------

@pytest.fixture(scope="module")
def cmed(tmp_path_factory) -> ref.ListaDaCmed:
    remedios = [remedio(1), remedio(2, CAP="Sim"), remedio(3, **{"REGIME DE PREÇO": "Liberado", "CAP": "Sim"}),
                remedio(4, **{"APRESENTAÇÃO": "20 MG/ML SOL OR CT FR PLAS X 100 ML", "CONFAZ 87": "Sim", "ANÁLISE RECURSAL": "(AR)"})]
    return ref.ler_cmed(lista_da_cmed(tmp_path_factory.mktemp("cmed") / "x.xlsx", remedios))


def test_sem_cap_o_limite_e_o_preco_fabrica(cmed):
    """A coluna PMVG vem preenchida mesmo sem CAP, 20% abaixo. Lida direto, ela rebaixaria o limite de três em cada quatro remédios."""
    sem_cap, com_cap, liberado, _ = cmed.apresentacoes
    posicao = ref.ALIQUOTAS.index("18%")
    assert sem_cap.pmvg[posicao] < sem_cap.pf[posicao]
    assert ref.limite_para_o_governo(sem_cap, "18%") == (sem_cap.pf[posicao], "PF")
    assert ref.limite_para_o_governo(com_cap, "18%") == (com_cap.pmvg[posicao], "PMVG")
    assert ref.limite_para_o_governo(liberado, "18%") is None


def test_cada_aliquota_tem_o_seu_limite(cmed):
    limites = [ref.limite_para_o_governo(cmed.apresentacoes[0], aliquota)[0] for aliquota in ref.ALIQUOTAS]
    assert limites == [100.0 + posicao for posicao in range(26)]
    for estranha in ("18", "18 %", "24%", "", None):
        with pytest.raises(ValueError, match="Alíquota"):
            ref.limite_para_o_governo(cmed.apresentacoes[0], estranha)


@pytest.mark.parametrize("apresentacao,esperado", [
    ("500 MG COM CT BL AL PLAS X 20", ("comprimido", 20)), ("50 MG + 12,5 MG COM REV CT BL AL PLAS TRANS X 30", ("comprimido", 30)),
    ("250 MG CAP DURA CT BL AL PLAS OPC X 12", ("cápsula", 12)), ("10 MG DRG CT BL X 20", ("drágea", 20)),
    ("500 MG COM CX BL AL PLAS X 500 (EMB HOSP)", ("comprimido", 500)), ("500 MG  COM CT BL X 20", ("comprimido", 20)),
    ("100 MG COM CT 50 STR X 10", None), ("20 MG COM REV CT BL AL PLAS PVDC 40 TRANS X 30", None),
    ("90 MG COM REV CT BL AL X 7 + 180 MG COM REV CT BL AL X 21", None), ("20 MG/G CREM VAG X 40 G + 150 MG CAP DURA CT BL X 1", None),
    ("20 MG/ML SOL OR CT FR PLAS X 100 ML", None), ("500 MG PO SOL INJ CT FA X 1", None), ("500 MG COM CT BL AL PLAS X 0", None),
    ("500 MG COM", None), ("", None)])
def test_quantidade_na_embalagem_so_quando_nao_ha_duvida(apresentacao, esperado):
    assert ref.unidades_na_embalagem(apresentacao) == esperado


# ---------- referências ----------

RESUMO = ref.ResumoDaAnp("2026-11", "PA", "GASOLINA", "litro", 6.5, 6.25, 6.75, 6.0, 7.0, 40, 12)
RESUMOS = {("2026-11", "PA", "GASOLINA"): RESUMO, ("2026-11", "AP", "GASOLINA"): RESUMO._replace(uf="AP", postos=ref.MINIMO_DE_POSTOS - 1),
           ("2026-02", "PA", "GASOLINA"): RESUMO._replace(mes="2026-02", postos=ref.MINIMO_DE_POSTOS)}


def test_referencia_da_anp():
    referencia = ref.referencia_da_anp(RESUMOS, "2026-11", "PA", "GASOLINA")
    assert (referencia.valor, referencia.faixa, referencia.unidade, referencia.uf) == (6.5, (6.25, 6.75), "litro", "PA")
    assert (referencia.de, referencia.ate) == (date(2026, 11, 1), date(2026, 11, 30)) and "varejo" in referencia.ressalva
    assert ref.referencia_da_anp(RESUMOS, "2026-02", "PA", "GASOLINA").ate == date(2026, 2, 28)
    assert ref.referencia_da_anp(RESUMOS, "2026-11", "AP", "GASOLINA") is None  # postos de menos
    assert ref.referencia_da_anp(RESUMOS, "2026-10", "PA", "GASOLINA") is None


def test_referencia_da_cmed(cmed):
    ate = date(2026, 12, 31)
    embalagem = ref.referencia_da_cmed(cmed, cmed.apresentacoes[1], "17%", "embalagem", ate)
    unidade = ref.referencia_da_cmed(cmed, cmed.apresentacoes[1], "17%", "comprimido", ate)
    assert embalagem.valor == pytest.approx(unidade.valor * 20) and embalagem.faixa == (None, embalagem.valor)
    assert (embalagem.de, embalagem.ate, embalagem.aliquota) == (date(2026, 12, 24), ate, "17%")
    assert "PMVG" in embalagem.ressalva and "17%" in embalagem.ressalva and "limite regulatório" in embalagem.ressalva
    assert "PF da CMED" in ref.referencia_da_cmed(cmed, cmed.apresentacoes[0], "17%", "embalagem", ate).ressalva
    assert ref.referencia_da_cmed(cmed, cmed.apresentacoes[2], "17%", "embalagem", ate) is None  # preço liberado
    assert ref.referencia_da_cmed(cmed, cmed.apresentacoes[3], "17%", "comprimido", ate) is None  # solução em frasco
    assert ref.referencia_da_cmed(cmed, cmed.apresentacoes[1], "17%", "cápsula", ate) is None
    with pytest.raises(ValueError, match="vigência"):
        ref.referencia_da_cmed(cmed, cmed.apresentacoes[1], "17%", "embalagem", date(2026, 12, 23))


def test_isencao_e_analise_recursal_vao_na_ressalva(cmed):
    ressalva = ref.referencia_da_cmed(cmed, cmed.apresentacoes[3], "0%", "embalagem", date(2026, 12, 31)).ressalva
    assert "isenta de ICMS" in ressalva and "Análise Recursal" in ressalva
    assert "isenta" not in ref.referencia_da_cmed(cmed, cmed.apresentacoes[0], "0%", "embalagem", date(2026, 12, 31)).ressalva


# ---------- comparação ----------

COMPRA = ref.Compra(7.8, "litro", date(2026, 11, 15), uf="PA")


def test_comparacao_com_a_anp():
    referencia = ref.referencia_da_anp(RESUMOS, "2026-11", "PA", "GASOLINA")
    assert ref.comparar_com_referencia(COMPRA, referencia) == ref.Comparacao(1.2, None, 6.5, (6.25, 6.75), "litro", ref.RESSALVA_DA_ANP)


def test_comparacao_com_a_cmed(cmed):
    referencia = ref.referencia_da_cmed(cmed, cmed.apresentacoes[0], "sem impostos", "comprimido", date(2026, 12, 31))
    compra = ref.Compra(2.5, "comprimido", date(2026, 12, 26), aliquota="sem impostos")
    resultado = ref.comparar_com_referencia(compra, referencia)
    assert (resultado.razao, resultado.valor_de_referencia, resultado.faixa) == (0.5, 5.0, (None, 5.0)) and "sem impostos" in resultado.ressalva


@pytest.mark.parametrize("troca,motivo", [
    ({"unidade": "galão"}, ref.OUTRA_UNIDADE), ({"unidade": "m³"}, ref.OUTRA_UNIDADE), ({"unidade": None}, ref.UNIDADE_DESCONHECIDA),
    ({"dia": date(2026, 10, 31)}, ref.OUTRA_DATA), ({"dia": date(2026, 12, 1)}, ref.OUTRA_DATA), ({"dia": None}, ref.OUTRA_DATA),
    ({"uf": "SP"}, ref.OUTRA_UF), ({"uf": None}, ref.OUTRA_UF),
    *(({"preco": preco}, ref.PRECO_INVALIDO) for preco in (0, -1.0, None, math.nan, math.inf, "7,8", True))])
def test_o_que_nao_e_a_mesma_medida_nao_tem_razao(troca, motivo):
    referencia = ref.referencia_da_anp(RESUMOS, "2026-11", "PA", "GASOLINA")
    resultado = ref.comparar_com_referencia(COMPRA._replace(**troca), referencia)
    assert (resultado.razao, resultado.motivo) == (None, motivo) and resultado.ressalva == ref.RESSALVA_DA_ANP


@pytest.mark.parametrize("unidade,aliquota,motivo", [("comprimido", "18%", ref.OUTRA_UNIDADE), ("embalagem", "17%", ref.OUTRA_ALIQUOTA),
                                                      ("embalagem", None, ref.OUTRA_ALIQUOTA), ("embalagem", "18% ALC", ref.OUTRA_ALIQUOTA)])
def test_caixa_nao_se_compara_com_comprimido_nem_uma_aliquota_com_outra(cmed, unidade, aliquota, motivo):
    referencia = ref.referencia_da_cmed(cmed, cmed.apresentacoes[0], "18%", "embalagem", date(2026, 12, 31))
    assert ref.comparar_com_referencia(ref.Compra(1.0, unidade, date(2026, 12, 24), aliquota=aliquota), referencia).motivo == motivo


def test_sem_referencia_e_sem_nota():
    assert ref.comparar_com_referencia(COMPRA, None) == ref.Comparacao(None, ref.SEM_REFERENCIA)
    # A comparação traz números e contexto. Nenhum campo classifica o preço, a compra ou o órgão.
    assert ref.Comparacao._fields == ("razao", "motivo", "valor_de_referencia", "faixa", "unidade", "ressalva")


# ---------- referência de valor muito pequeno ----------

def cmed_hospitalar(pasta, pf: float) -> ref.ListaDaCmed:
    return ref.ler_cmed(lista_da_cmed(pasta / "hospitalar.xlsx", [remedio(pf=pf, **{"APRESENTAÇÃO": "10 MG COM X 1000 (EMB HOSP)"})]))


@pytest.mark.parametrize("limite,por_comprimido", [(0.04, 0.00004), (0.05, 0.00005)])
def test_limite_pequeno_da_cmed_por_comprimido_nao_vira_zero(tmp_path, limite, por_comprimido):
    lista, dia = cmed_hospitalar(tmp_path, limite), date(2026, 12, 26)
    referencia = ref.referencia_da_cmed(lista, lista.apresentacoes[0], "sem impostos", "comprimido", dia)
    assert (referencia.valor, referencia.faixa) == (por_comprimido, (None, por_comprimido))
    resultado = ref.comparar_com_referencia(ref.Compra(por_comprimido, "comprimido", dia, aliquota="sem impostos"), referencia)
    assert (resultado.razao, resultado.motivo) == (1.0, None)


def gravar_e_ler(resumos, caminho) -> ref.SerieDaAnp:
    procedencia = {"arquivo": "mes.csv", "url": URL, "bytes": 10, "sha256": "0" * 64, "coletado_em": "2026-12-25T05:00:00Z"}
    ref.salvar_anp(ref.montar_anp(resumos.values(), [procedencia]), caminho)
    return ref.carregar_anp(caminho)


def test_falha_na_gravacao_da_anp_preserva_o_arquivo_e_nao_deixa_sobra(tmp_path, monkeypatch):
    (tmp_path / "fonte").mkdir()
    linhas = [linha_da_anp(posto=posto(n)) for n in range(ref.MINIMO_DE_POSTOS)]
    resumos = ref.agregar_anp(ref.ler_anp([arquivo(tmp_path / "fonte", linhas)]))
    destino = tmp_path / "saida" / "anp.json"
    gravar_e_ler(resumos, destino)
    antes = destino.read_bytes()

    def falhar(*_):
        raise PermissionError("arquivo em uso")
    monkeypatch.setattr(Path, "replace", falhar)
    with pytest.raises(PermissionError, match="em uso"):
        gravar_e_ler(resumos, destino)
    assert [item.name for item in destino.parent.iterdir()] == ["anp.json"] and destino.read_bytes() == antes


@pytest.mark.parametrize("texto,valor", [("0,00004", 0.00004), ("0,00005", 0.00005)])
def test_quartis_pequenos_da_anp_nao_viram_zero_e_passam_no_contrato(tmp_path, texto, valor):
    linhas = [linha_da_anp(preco=texto, posto=posto(n)) for n in range(ref.MINIMO_DE_POSTOS)]
    resumos = ref.agregar_anp(ref.ler_anp([arquivo(tmp_path, linhas)]))
    resumo, = resumos.values()
    assert (resumo.q1, resumo.mediana, resumo.q3) == (valor, valor, valor)
    lida = gravar_e_ler(resumos, tmp_path / "anp.json")
    assert lida.resumos == resumos
    resultado = ref.comparar_com_referencia(COMPRA._replace(preco=valor), ref.referencia_da_anp(lida.resumos, "2026-11", "PA", "GASOLINA"))
    assert (resultado.razao, resultado.motivo) == (1.0, None)


@pytest.mark.parametrize("valor", [0, 0.0, -6.5, math.nan, math.inf, -math.inf, None])
def test_referencia_sem_valor_positivo_conta_como_falta_de_referencia(valor):
    referencia = replace(ref.referencia_da_anp(RESUMOS, "2026-11", "PA", "GASOLINA"), valor=valor)
    assert ref.comparar_com_referencia(COMPRA, referencia) == ref.Comparacao(None, ref.SEM_REFERENCIA)


def test_razao_que_nao_cabe_num_numero_nao_vira_infinito():
    referencia = replace(ref.referencia_da_anp(RESUMOS, "2026-11", "PA", "GASOLINA"), valor=0.00004)
    resultado = ref.comparar_com_referencia(COMPRA._replace(preco=1e308), referencia)
    assert (resultado.razao, resultado.motivo) == (None, ref.PRECO_INVALIDO)


@pytest.mark.parametrize("preco", [0.0000500001, 0.00006, 0.0001, 0.00014, 1.2345, 1.23456, 6.5, 119.99, 1234.56])
def test_preco_normal_continua_com_quatro_casas(preco):
    coletas = [ref.Coleta("GASOLINA", "PA", "BELEM", date(2026, 11, 10), preco, "litro", n) for n in range(3)]
    resumo, = ref.agregar_anp(coletas).values()
    assert [repr(valor) for valor in (resumo.q1, resumo.mediana, resumo.q3)] == [repr(round(preco, 4))] * 3


def resumir(precos) -> dict[tuple[str, str, str], ref.ResumoDaAnp]:
    return ref.agregar_anp(ref.Coleta("GASOLINA", "PA", "BELEM", date(2026, 11, 10), preco, "litro", n) for n, preco in enumerate(precos))


@pytest.mark.parametrize("precos,esperado", [
    ([0.0000500001] * 5, [0.0001] * 5), ([0.000051] * 4 + [0.00006], [0.0001] * 5), ([0.000011111119] * 5, [0.00001111112] * 5),
    ([0.000011111111] * 5, [0.00001111111] * 5), ([6.49996] * 5, [6.5] * 5),
    ([0.00004, 0.00005, 0.0000500001, 0.00006, 6.49996], [0.00004, 0.00005, 0.0001, 0.0001, 6.5])])
def test_minimo_e_maximo_seguem_o_arredondamento_dos_quartis(tmp_path, precos, esperado):
    """Com o mínimo ou o máximo sem arredondar, um quartil arredondado passava deles e o arquivo gravado não abria mais."""
    resumos = resumir(precos)
    resumo, = gravar_e_ler(resumos, tmp_path / "anp.json").resumos.values()
    assert [resumo.minimo, resumo.q1, resumo.mediana, resumo.q3, resumo.maximo] == esperado == sorted(esperado)
    assert resumos == {("2026-11", "PA", "GASOLINA"): resumo}


@pytest.mark.parametrize("precos", [(5.99, 6.09, 6.19, 6.29, 6.49), (3.899, 4.05, 4.199, 4.2, 4.999), (89.9, 100.0, 119.99, 125.5, 1234.56),
                                    (0.0001, 0.0002, 1.2345, 2.3456, 9.9999)])
def test_preco_com_ate_quatro_casas_e_gravado_como_veio(tmp_path, precos):
    resumo, = gravar_e_ler(resumir(precos), tmp_path / "anp.json").resumos.values()
    assert [repr(valor) for valor in (resumo.minimo, resumo.q1, resumo.mediana, resumo.q3, resumo.maximo)] == [repr(preco) for preco in precos]


def test_arredondamento_nunca_inverte_a_ordem():
    divisa = [math.nextafter(0.00005, 0), 0.00005, math.nextafter(0.00005, 1)]
    valores = sorted([5e-324, 1e-300, 1e308, *divisa, *(passo * 10.0 ** expoente for expoente in range(-9, 4) for passo in range(1, 1000))])
    arredondados = [ref._arredondar(valor) for valor in valores]
    assert arredondados == sorted(arredondados) and arredondados[0] > 0
    assert [ref._arredondar(valor) for valor in divisa] == [0.00005, 0.00005, 0.0001]


@pytest.mark.parametrize("limite,por_comprimido", [(0.1, 0.0001), (0.06, 0.0001), (1234.56, 1.2346), (6500.0, 6.5)])
def test_limite_normal_da_cmed_continua_com_quatro_casas(tmp_path, limite, por_comprimido):
    lista = cmed_hospitalar(tmp_path, limite)
    referencia = ref.referencia_da_cmed(lista, lista.apresentacoes[0], "sem impostos", "comprimido", date(2026, 12, 26))
    assert repr(referencia.valor) == repr(por_comprimido)


@pytest.mark.parametrize("texto,esperado", [
    ("L", "litro"), ("Litro  ", "litro"), ("Botijão 13,00 KG", "botijão de 13 kg"), ("BOTIJÃO 13 KG", "botijão de 13 kg"),
    ("Botijão 45,00 KG", None),
    ("Botijão 13,50 KG", None), ("COMPR", "comprimido"), ("CÁPSULA", "cápsula"), ("Metro Cúbico", "m³"), ("UNIDADE", None), ("CAIXA", None),
    ("FRASCO 100,00 ML", None), ("GALÃO", None), ("SEM UNIDADE", None), ("", None), (None, None)])
def test_unidade_da_compra(texto, esperado):
    """O mesmo código de GLP é comprado em botijão de 13 e de 45 kg, e a ANP só pesquisa o de 13."""
    assert ref.unidade_fisica(texto) == esperado


def test_codigo_ambiguo_nao_tem_produto_da_anp():
    assert set(ref.PRODUTO_DO_CODIGO.values()) <= set(ref.UNIDADE_DO_PRODUTO)
    assert not {461507, 461508, 461509, 461549, 461552, 461555} & set(ref.PRODUTO_DO_CODIGO)


# ---------- lugar dos arquivos e download ----------

CATALOGO = {"intervalo": 0.0, "bloqueios": 3, "fontes": {"www.gov.br": {"nome": "Teste", "teto": 40}}}


def coletor(pasta, respostas: dict, chamadas=None) -> Coletor:
    """Responde pelo endereço. Cada resposta é (status, cabeçalhos, blocos) ou só os bytes."""
    def fluxo(url, cabecalhos, tempo):
        if chamadas is not None:
            chamadas.append(url)
        resposta = respostas[url]
        status, cabecalhos, blocos = resposta if isinstance(resposta, tuple) else (200, {"Content-Length": str(len(resposta))}, [resposta])
        return status, cabecalhos, iter(blocos), lambda: None

    def simples(url, *resto, **pedido):
        return 200, {}, respostas[url]
    return Coletor(CATALOGO, pasta / "cache", simples, lambda segundos: None, lambda: 0.0, fluxo)


URL = "https://www.gov.br/exemplo/arquivo.csv"


@pytest.mark.parametrize("onde", ["x.csv", "docs/x.csv", "investigacao/resultados/x.csv", "dados/../docs/x.csv"])
def test_arquivo_da_fonte_nao_vai_para_pasta_versionada(tmp_path, onde):
    destino = PASTA_DADOS.parent / onde
    with pytest.raises(ValueError, match="dados/"):
        ref.baixar(coletor(tmp_path, {}), URL, destino)  # nem chega a pedir: o endereço falso não existe
    assert not destino.exists() and em_pasta_versionada(destino)


def test_outro_repositorio_tambem_e_recusado(tmp_path):
    (tmp_path / ".git").mkdir()
    with pytest.raises(ValueError, match="dados/"):
        ref.conferir_destino(tmp_path / "a" / "x.csv")
    assert not em_pasta_versionada(PASTA_DADOS / "referencias" / "x.csv")


def test_a_raiz_de_outro_repositorio_tambem_conta(tmp_path, capsys):
    """--pasta recebe um diretório, e ele pode ser a própria raiz: a trava não pode olhar só as pastas de cima."""
    outro = tmp_path / "outro"
    (outro / ".git").mkdir(parents=True)
    assert em_pasta_versionada(outro) and em_pasta_versionada(outro / "x" / "y.csv") and not em_pasta_versionada(tmp_path)
    assert ref.main(["resumir-anp", "--pasta", str(outro), "--saida", str(tmp_path / "anp.json")]) == 1
    assert "fora de qualquer repositório" in capsys.readouterr().err


def test_download_grava_inteiro_e_diz_a_procedencia(tmp_path):
    destino = tmp_path / "nova" / "x.csv"
    dados = ref.baixar(coletor(tmp_path, {URL: b"conteudo"}), URL, destino)
    assert destino.read_bytes() == b"conteudo" and (dados["url"], dados["bytes"], len(dados["sha256"])) == (URL, 8, 64)
    with pytest.raises(ValueError, match="Já existe"):
        ref.baixar(coletor(tmp_path, {URL: b"outro"}), URL, destino)
    assert destino.read_bytes() == b"conteudo" and [item.name for item in destino.parent.iterdir()] == ["x.csv"]


def cair():
    yield b"metade"
    raise ConnectionError("caiu")


@pytest.mark.parametrize("resposta", [(404, {}, [b"nada"]), (200, {"Content-Length": "9"}, [b"menos"]), (200, {}, []), (200, {}, "cair")])
def test_download_incompleto_nao_deixa_arquivo(tmp_path, resposta):
    if resposta[2] == "cair":
        resposta = (200, {}, cair())
    with pytest.raises(Exception, match="404|incompleto|ConnectionError"):
        ref.baixar(coletor(tmp_path, {URL: resposta}), URL, tmp_path / "x" / "x.csv")
    assert not list((tmp_path / "x").iterdir()) if (tmp_path / "x").exists() else True


@pytest.mark.parametrize("tamanho", ["abc", "-5", "", "5.0", "5, 5", "٥", "9" * 5000])
def test_tamanho_declarado_que_nao_e_numero_nao_deixa_arquivo(tmp_path, tamanho):
    destino = tmp_path / "x" / "x.csv"
    with pytest.raises(ref.FonteNaoEntregou) as erro:
        ref.baixar(coletor(tmp_path, {URL: (200, {"Content-Length": tamanho}, [b"menos"])}), URL, destino)
    assert str(erro.value) == "O arquivo chegou vazio ou incompleto" and not list(destino.parent.iterdir())


def test_tamanho_declarado_com_espaco_em_volta_e_aceito(tmp_path):
    assert ref.baixar(coletor(tmp_path, {URL: (200, {"Content-Length": " 5 "}, [b"menos"])}), URL, tmp_path / "x.csv")["bytes"] == 5


@pytest.mark.parametrize("etapa", ["write_text", "replace"])
def test_falha_ao_gravar_o_manifesto_preserva_o_anterior_e_nao_deixa_sobra(tmp_path, monkeypatch, etapa):
    """O arquivo baixado sai junto: sem estar no manifesto, ele faria a execução seguinte parar."""
    pasta, manifesto, original = tmp_path / "fonte", {}, getattr(Path, etapa)
    cliente = coletor(tmp_path, {URL: b"conteudo"})
    ref.trazer(pasta, "a.csv", URL, cliente, manifesto)
    antes = (pasta / ref.MANIFESTO).read_bytes()
    assert ref.ler_manifesto(pasta) == manifesto and b"\r" not in antes
    assert sorted(item.name for item in pasta.iterdir()) == ["a.csv", ref.MANIFESTO]

    def falhar(caminho, *resto, **opcoes):
        if caminho.stem == Path(ref.MANIFESTO).stem:  # o arquivo baixado também troca de nome, e essa troca vale
            raise PermissionError("arquivo em uso")
        return original(caminho, *resto, **opcoes)
    with monkeypatch.context() as troca:
        troca.setattr(Path, etapa, falhar)
        with pytest.raises(PermissionError, match="em uso"):
            ref.trazer(pasta, "b.csv", URL, cliente, manifesto)
    assert (pasta / ref.MANIFESTO).read_bytes() == antes and list(manifesto) == ["a.csv"]
    assert sorted(item.name for item in pasta.iterdir()) == ["a.csv", ref.MANIFESTO]

    ref.trazer(pasta, "b.csv", URL, cliente, manifesto)
    assert sorted(manifesto) == ["a.csv", "b.csv"] and ref.ler_manifesto(pasta) == manifesto
    assert all(ref.integro(pasta, nome, manifesto) for nome in manifesto)


@pytest.mark.parametrize("conteudo", [
    b"", b'{"SEGREDO": ', b'{"SEGREDO": {}, "SEGREDO": {}}', b'{"a.csv": {"SEGREDO": 1, "SEGREDO": 2}}', b'["SEGREDO"]', b"null", b'"SEGREDO"',
    b'{"a.csv": "SEGREDO"}', b'{"a.csv": null}', b'{"a.csv": {}, "b.csv": ["SEGREDO"]}', b'{"SEGREDO": "\xff"}', b"[" * 100_000],
    ids=["vazio", "quebrado", "chave-repetida", "chave-repetida-na-entrada", "lista", "nulo", "texto", "entrada-em-texto", "entrada-nula",
         "entrada-em-lista", "outra-codificacao", "aninhado"])
def test_manifesto_fora_do_formato_e_recusado_sem_mostrar_o_conteudo(tmp_path, conteudo):
    (tmp_path / ref.MANIFESTO).write_bytes(conteudo)
    with pytest.raises(ref.ReferenciaInvalida, match="manifesto") as erro:
        ref.ler_manifesto(tmp_path)
    assert recusa_limpa(erro)


def test_manifesto_que_nao_da_para_ler_e_recusado_e_o_ausente_e_vazio(tmp_path, monkeypatch):
    assert ref.ler_manifesto(tmp_path) == ref.ler_manifesto(tmp_path / "nada") == {}
    (tmp_path / ref.MANIFESTO).write_text("{}", encoding="utf-8")
    assert ref.ler_manifesto(tmp_path) == {}

    def falhar(*_, **__):
        raise PermissionError("SEGREDO")
    monkeypatch.setattr(Path, "read_text", falhar)
    with pytest.raises(ref.ReferenciaInvalida, match="manifesto") as erro:
        ref.ler_manifesto(tmp_path)
    assert recusa_limpa(erro)


@pytest.mark.parametrize("entrada", [{}, {"url": URL}, {"sha256": None}, {"sha256": 1}, {"sha256": ["0" * 64]}, None, "texto", ["sha256"]])
def test_entrada_do_manifesto_sem_sha256_em_texto_nao_e_integra(tmp_path, entrada):
    (tmp_path / "a.csv").write_bytes(b"conteudo")
    assert ref.integro(tmp_path, "a.csv", {"a.csv": entrada}) is False


def anp_com_manifesto(pasta, **troca) -> list[str]:
    """Um CSV da ANP que dá resumo, com o SHA-256 certo no manifesto. Em `troca`, None tira o campo."""
    conteudo = csv_da_anp([linha_da_anp(posto=posto(n)) for n in range(ref.MINIMO_DE_POSTOS)])
    (pasta / "mes.csv").write_bytes(conteudo)
    dados = {"url": URL, "bytes": len(conteudo), "sha256": hashlib.sha256(conteudo).hexdigest(), "coletado_em": "2026-12-25T05:00:00Z",
             "tipo": "text/csv", "segundos": 0.1, **troca}
    manifesto = {"mes.csv": {campo: valor for campo, valor in dados.items() if valor is not None}}
    (pasta / ref.MANIFESTO).write_text(json.dumps(manifesto), encoding="utf-8")
    return ["mes.csv"]


PROCEDENCIA_INVALIDA = [
    {"url": None}, {"bytes": None}, {"coletado_em": None}, {"url": None, "bytes": None, "coletado_em": None},
    {"url": "https://exemplo.org/SEGREDO.csv"}, {"url": "http://www.gov.br/SEGREDO.csv"}, {"url": "https://www.gov.br.exemplo.org/SEGREDO"},
    {"url": ["SEGREDO"]}, {"bytes": 0}, {"bytes": -1}, {"bytes": True}, {"bytes": 10.0}, {"bytes": "SEGREDO"}, {"coletado_em": "SEGREDO"},
    {"coletado_em": "2026-12-25"}, {"coletado_em": 20261225}]


@pytest.mark.parametrize("troca", PROCEDENCIA_INVALIDA, ids=str)
def test_resumir_recusa_procedencia_incompleta_ou_fora_do_contrato_antes_de_ler(tmp_path, monkeypatch, troca):
    nomes = anp_com_manifesto(tmp_path, **troca)
    monkeypatch.setattr(ref, "ler_anp", lambda *_: pytest.fail("leu o CSV"))
    with pytest.raises(ref.ReferenciaInvalida, match="manifesto") as erro:
        ref.resumir_da_anp(tmp_path, nomes)
    assert recusa_limpa(erro)


def test_serie_resumida_de_um_manifesto_completo_abre_depois_de_gravada(tmp_path):
    feita = ref.resumir_da_anp(tmp_path, anp_com_manifesto(tmp_path))
    ref.salvar_anp(feita, tmp_path / "anp.json")
    assert ref.carregar_anp(tmp_path / "anp.json") == feita


@pytest.mark.parametrize("troca", [{"url": "https://exemplo.org/SEGREDO.csv"}, {"bytes": 0}, {"a_mais": "SEGREDO"}], ids=str)
def test_montar_recusa_arquivo_que_a_leitura_da_serie_recusaria(troca):
    procedencia = {"arquivo": "mes.csv", "url": URL, "bytes": 10, "sha256": "0" * 64, "coletado_em": "2026-12-25T05:00:00Z", **troca}
    with pytest.raises(ref.ReferenciaInvalida, match="de onde") as erro:
        ref.montar_anp(resumir([6.5] * ref.MINIMO_DE_POSTOS).values(), [procedencia])
    assert recusa_limpa(erro)


# ---------- medição 20 ----------

SHPC = "/anp/pt-br/centrais-de-conteudo/dados-abertos/arquivos/shpc"
CMED = "/anvisa/pt-br/assuntos/medicamentos/cmed/precos/arquivos"


def pagina(*ligacoes) -> str:
    return "".join(f'<li><a class="x" href="{endereco}" target="_blank"><span>{texto}</span></a></li>' for texto, endereco in ligacoes)


PAGINA_DA_ANP = pagina(
    ("Metadados", f"{SHPC}/metadados-1.pdf"), ("1º semestre de 2026", f"{SHPC}/dsas/ca/ca-2026-01.zip"),
    ("2° semestre de 2025", f"{SHPC}/dsas/ca/ca-2025-02.zip"),
    ("1º semestre de 2025", f"{SHPC}/dsas/ca/ca-2025-01.zip"), ("1º semestre de 2026", f"{SHPC}/dsas/glp/glp-2026-01.csv"),
    ("Dezembro de 2026", f"{SHPC}/dsan/2026/12-glp.csv"),  # só um dos três grupos já saiu
    ("Novembro de 2026", f"{SHPC}/dsan/2026/11-gasolina-etanol.csv"), ("Novembro de 2026", f"{SHPC}/dsan/2026/11-diesel-gnv.csv"),
    ("Novembro de 2026", f"{SHPC}/dsan/2026/11-glp.csv"), ("Fevereiro de 2026", f"{SHPC}/dsan/2026/02-cados-abertos-preco-gasolina-etanol.csv"),
    ("Abril de 2026", f"{SHPC}/dsan/2026/04-dados-abertos-precos-glp"), ("GLP P13", f"{SHPC}/qus/ultimas-4-semanas-glp.csv"))
PAGINA_DA_CMED = pagina(("PMC - xls", f"{CMED}/lista_pmc_20261224_112947124.xlsx/@@download/file"),
                        ("PMVG - xls", f"{CMED}/lista_pmvg_20261224_112947124.xlsx/@@download/file"), ("PDF", f"{CMED}/lista_conformidade_2021.pdf"))


def test_enderecos_saem_da_pagina_e_nao_de_um_padrao():
    mensais = ref.mensais_da_anp(PAGINA_DA_ANP)
    assert mensais[("2026-02", "gasolina-etanol")].endswith("02-cados-abertos-preco-gasolina-etanol.csv")
    assert ("2026-04", "glp") in mensais and len(mensais) == 6 and all(endereco.startswith("https://www.gov.br/") for endereco in mensais.values())
    assert list(ref.semestrais_da_anp(PAGINA_DA_ANP, "ca")) == ["2026-1", "2025-2", "2025-1"]
    assert list(ref.semestrais_da_anp(PAGINA_DA_ANP, "glp")) == ["2026-1"]
    assert {tipo: ref.nome_do_arquivo(endereco) for tipo, endereco in m20.listas_da_cmed(PAGINA_DA_CMED).items()} == {
        "pmc": "lista_pmc_20261224_112947124.xlsx", "pmvg": "lista_pmvg_20261224_112947124.xlsx"}


def test_baixar_escolhe_o_ultimo_mes_completo_e_nao_repete_pedido(tmp_path, capsys):
    estados = next(endereco for nome, endereco, _ in m20.SONDAS if nome.startswith("ANP"))
    respostas = {endereco: texto.encode() for endereco, texto in zip(m20.PAGINAS.values(), (PAGINA_DA_ANP, PAGINA_DA_CMED, "vazia"))}
    respostas[estados] = pagina(("Estados", "/anp/shlp/mensal/mensal-estados-desde-jan2013.xlsx")).encode()
    for texto in (PAGINA_DA_ANP, PAGINA_DA_CMED, respostas[estados].decode()):
        respostas |= {endereco: f"arquivo {endereco}".encode() for endereco, _ in ref.ligacoes(texto)}
    chamadas, pasta = [], tmp_path / "referencias"
    m20.baixar(pasta, coletor(tmp_path, respostas, chamadas))
    manifesto = ref.ler_manifesto(pasta)
    assert sorted(manifesto) == ["anp/2026-11-diesel-gnv.csv", "anp/2026-11-gasolina-etanol.csv", "anp/2026-11-glp.csv",
                                 "anp/ca-2025-02.zip", "anp/ca-2026-01.zip",
                                 "anp/mensal-estados-desde-jan2013.xlsx", "anp/metadados.pdf", "cmed/lista_pmc_20261224.xlsx",
                                 "cmed/lista_pmvg_20261224.xlsx",
                                 "paginas/anp.html", "paginas/cmed.html", "paginas/cmed_anos_anteriores.html"]
    assert len(chamadas) == 12 and all(ref.integro(pasta, nome, manifesto) for nome in manifesto)
    m20.baixar(pasta, coletor(tmp_path, respostas, chamadas))
    assert len(chamadas) == 12
    (pasta / "anp/2026-11-glp.csv").write_bytes(b"mexido")
    with pytest.raises(ref.ReferenciaInvalida, match="não bate com o manifesto"):
        m20.baixar(pasta, coletor(tmp_path, respostas, chamadas))
    assert m20.main(["medir", "--pasta", str(pasta)]) == 1 and "não batem com o manifesto" in capsys.readouterr().err


def pagina_da_virada(*meses, semestre="2") -> str:
    """Os meses pedidos, com os três grupos, e o semestre que os cobre publicado ao mesmo tempo."""
    return pagina(*((f"{mes} de {ano}", f"{SHPC}/dsan/{ano}/{numero}-{grupo}.csv") for mes, ano, numero in meses for grupo in ref.GRUPOS),
                  *((f"{semestre}º semestre de 2026", f"{SHPC}/dsas/{grupo}/{grupo}-2026-0{semestre}.csv") for grupo in ("ca", "glp")),
                  (f"{'1' if semestre == '2' else '2'}º semestre de {'2026' if semestre == '2' else '2025'}",
                   f"{SHPC}/dsas/ca/ca-{'2026-01' if semestre == '2' else '2025-02'}.csv"))


DEZEMBRO, NOVEMBRO, JANEIRO, JUNHO = ("Dezembro", 2026, "12"), ("Novembro", 2026, "11"), ("Janeiro", 2027, "01"), ("Junho", 2026, "06")


def test_mensal_que_o_ultimo_semestre_ja_cobre_nao_e_baixado():
    """O semestral de GLP não entra nesta medição, então o mensal de GLP continua."""
    semestrais = ["anp/ca-2026-01.csv", "anp/ca-2026-02.csv"]
    assert sorted(m20.arquivos_da_anp(pagina_da_virada(DEZEMBRO, NOVEMBRO))) == ["anp/2026-12-glp.csv", *semestrais]
    assert sorted(m20.arquivos_da_anp(pagina_da_virada(NOVEMBRO))) == ["anp/2026-11-glp.csv", *semestrais]
    assert sorted(m20.arquivos_da_anp(pagina_da_virada(DEZEMBRO, JANEIRO))) == [*(f"anp/2027-01-{grupo}.csv" for grupo in sorted(ref.GRUPOS)), *semestrais]
    assert sorted(m20.arquivos_da_anp(pagina_da_virada(JUNHO, semestre="1"))) == ["anp/2026-06-glp.csv", "anp/ca-2025-02.csv", "anp/ca-2026-01.csv"]


def test_virada_do_semestre_e_lida_e_conferida_sem_mes_repetido(tmp_path):
    nomes = sorted(m20.arquivos_da_anp(pagina_da_virada(DEZEMBRO, NOVEMBRO)))
    conteudo = {"anp/2026-12-glp.csv": [linha_da_anp("GLP", dia="10/12/2026", preco="120,00", unidade="R$ / 13 kg")],
                "anp/ca-2026-01.csv": [linha_da_anp(dia="10/06/2026", preco="5,00")],
                "anp/ca-2026-02.csv": [linha_da_anp(dia="10/11/2026", preco="6,00"), linha_da_anp(dia="10/12/2026", preco="7,00")]}
    (tmp_path / "anp").mkdir()
    for nome in nomes:
        arquivo(tmp_path, conteudo[nome], nome)
    resumos, conta = m20.medir_anp(tmp_path, nomes)
    assert conta["por_mes"] == {"2026-06": 1, "2026-11": 1, "2026-12": 2}
    por_grupo = m20.precos_do_mes(tmp_path, nomes, "2026-12")
    assert por_grupo == {("2026-12", "PA", "GLP"): [120.0], ("2026-12", "PA", "GASOLINA"): [7.0]}
    oficiais = [{"mes": "2026-12", "uf": "PA", "produto": produto, "contagem": 1, "media": preco, "minimo": preco, "maximo": preco}
                for produto, preco in (("GASOLINA", 7.0), ("GLP", 120.0))]
    conferido = m20.conferir_com_a_planilha(resumos, por_grupo, oficiais, "2026-12")
    assert conferido["grupos_em_comum"] == conferido["minimo_e_maximo_iguais"] == conferido["media_oficial_igual_a_simples_ate_um_centavo"] == 2


def test_planilha_oficial_confere_contagem_minimo_e_maximo(tmp_path):
    precos = (6.0, 6.2, 7.0)
    linhas = [linha_da_anp(preco=str(preco).replace(".", ","), posto=posto(n % 2), dia=f"{10 + n}/11/2026") for n, preco in enumerate(precos)]
    resumos = ref.agregar_anp(ref.ler_anp([arquivo(tmp_path, linhas)]))
    cabecalho = ["MÊS", "PRODUTO", "REGIÃO", "ESTADO", "NÚMERO DE POSTOS PESQUISADOS", "UNIDADE DE MEDIDA", "PREÇO MÉDIO REVENDA",
                 "PREÇO MÍNIMO REVENDA", "PREÇO MÁXIMO REVENDA"]
    oficial = xlsx(tmp_path / "estados.xlsx", {"ESTADOS": [
        ["AGÊNCIA"], ["Obs"], cabecalho, [46327, "GASOLINA COMUM", "NORTE", "PARA", 3, "R$/l", 6.6, 6, 7],
        [46327, "GLP", "SUL", "RIO GRANDE DO SUL", 9, "R$/13kg", 118.0, 100, 130]]})
    linhas_oficiais = m20.ler_estados(oficial)
    assert [(linha["mes"], linha["uf"], linha["produto"]) for linha in linhas_oficiais] == [("2026-11", "PA", "GASOLINA"), ("2026-11", "RS", "GLP")]
    conta = m20.conferir_com_a_planilha(resumos, {("2026-11", "PA", "GASOLINA"): list(precos)}, linhas_oficiais, "2026-11")
    assert (conta["grupos_na_planilha"], conta["grupos_em_comum"], conta["minimo_e_maximo_iguais"]) == (2, 1, 1)
    assert (conta["numero_de_postos_igual_ao_de_coletas"], conta["numero_de_postos_igual_ao_de_postos_distintos"]) == (1, 0)
    assert conta["media_oficial_igual_a_simples_ate_um_centavo"] == 0 and conta["diferenca_relativa_da_media_oficial_para_a_simples"]["mediana"] > 0


def compra_de_combustivel(**campos) -> dict:
    return {"codigoClasse": 9130, "codigoItemCatalogo": 461506, "criterioJulgamento": "V", "percentualMaiorDesconto": 0.0, "precoUnitario": 6.5,
            "siglaUnidadeFornecimento": "L", "capacidadeUnidadeFornecimento": 0, "siglaUnidadeMedida": None, "dataCompra": "2026-11-15",
            "estado": "PA", **campos}


def test_compras_do_cache_contra_a_anp():
    registros = [compra_de_combustivel(), compra_de_combustivel(precoUnitario=650.0), compra_de_combustivel(dataCompra="2025-01-10"),
                 compra_de_combustivel(estado="AP"), compra_de_combustivel(siglaUnidadeFornecimento="GL"),
                 compra_de_combustivel(codigoItemCatalogo=461508),
                 compra_de_combustivel(criterioJulgamento="D"), compra_de_combustivel(codigoClasse=7510)]
    conta = m20.comparar_combustiveis(registros, RESUMOS)
    assert (conta["registros"], conta["codigo_sem_produto_equivalente_na_anp"], conta["criterio_que_nao_e_preco_unitario"]) == (7, 1, 1)
    assert conta["resultado"] == {"comparado": 2, "mês que não foi baixado da ANP": 1, ref.SEM_REFERENCIA: 1, ref.UNIDADE_DESCONHECIDA: 1}
    assert conta["razao_abaixo_da_metade_ou_acima_do_dobro"] == 1 and conta["comparados_dentro_de_20_por_cento"] == 0.5


def test_nome_da_substancia_nao_depende_da_ordem():
    assert m20.palavras("CLORIDRATO DE MEPIVACAÍNA") == m20.palavras("Mepivacaína Cloridrato") != m20.palavras("MEPIVACAÍNA")


@pytest.mark.parametrize("texto,esperado", [("500 MG COM CT BL X 20", "500MG"), ("0.5 MG/ML SOL", "0,5MG/ML"), ("50 MG + 12,5 MG COM", None),
                                            ("2% + 1:100.000", None),
                                             ("SOL INJ 5 MG", None), ("500 MGX", None)])
def test_concentracao(texto, esperado):
    assert m20.concentracao(texto) == esperado


def test_concentracao_do_catalogo_so_quando_ha_uma():
    assert m20.concentracao_do_catalogo("PROPILEXEMPLO, DOSAGEM: 100 MG") == "100MG"
    assert m20.concentracao_do_catalogo("EXEMPLO, CONCENTRAÇÃO: 20 MG/ML, FORMA FARMACÊUTICA: PÓ") == "20MG/ML"
    assert m20.concentracao_do_catalogo("EXEMPLO, DOSAGEM: 100 MG, CONCENTRAÇÃO: 5 MG/ML") is None
    assert m20.concentracao_do_catalogo("EXEMPLO, DOSAGEM: 50 MG + 12,5 MG") is None and m20.concentracao_do_catalogo("EXEMPLO, USO: ORAL") is None


def test_casamento_com_a_cmed_nao_identifica_a_apresentacao(tmp_path):
    remedios = [remedio(1), remedio(2, 300.0), remedio(3, **{"APRESENTAÇÃO": "250 MG COM CT BL X 20"}),
                remedio(4, **{"SUBSTÂNCIA": "PRINCIPIO EXEMPLO;OUTRO"})]
    lista = ref.ler_cmed(lista_da_cmed(tmp_path / "x.xlsx", remedios))
    codigos = {1: (6505, "EXEMPLO PRINCIPIO", "EXEMPLO PRINCIPIO, DOSAGEM: 500 MG"),
               2: (6505, "PRINCIPIO EXEMPLO", "PRINCIPIO EXEMPLO, DOSAGEM: 250 MG"),
               3: (6505, "PRINCIPIO EXEMPLO", "PRINCIPIO EXEMPLO, DOSAGEM: 1 G"), 4: (6505, "PRINCIPIO EXEMPLO", "PRINCIPIO EXEMPLO"),
               5: (6505, "DESCONHECIDO", "DESCONHECIDO, DOSAGEM: 1 G"), 6: (7510, "CANETA", "CANETA")}
    pdms = [{"codigoClasse": 6505, "statusPdm": ativo, "nomePdm": nome}
            for nome, ativo in (("PRINCIPIO EXEMPLO", True), ("OUTRO", True), ("PRINCIPIO EXEMPLO", False))]
    registros = [{"codigoClasse": 6505, "dataCompra": "2026-11-10T00:00:00", "niFornecedor": "x"}]
    conta = m20.casar_medicamentos(codigos, pdms, registros, lista)
    assert (conta["pdms_ativos_da_classe"], conta["pdms_com_nome_igual_ao_de_uma_substancia"]) == (2, 1)
    assert conta["codigos_no_cache"] == {"codigos": 5, "com_apresentacao_na_mesma_concentracao": 2, "com_uma_apresentacao_so": 1,
                                         "sem_apresentacao_na_mesma_concentracao": 1, "sem_uma_concentracao_simples_na_descricao": 1,
                                         "sem_substancia_de_mesmo_nome": 1}
    assert conta["apresentacoes_por_codigo_casado"]["maximo"] == 2  # a associação com outro princípio ativo não entra
    # O mesmo código cabe em dois remédios, e o limite de um é quase o triplo do outro.
    assert conta["maior_limite_sobre_o_menor_no_mesmo_codigo"]["maximo"] == pytest.approx(308 / 108, abs=0.01)
    assert conta["registros_posteriores_a_publicacao_da_lista"] == 0 and conta["campos_do_registro_com_ean_registro_ou_ggrem"] == []


def test_resumo_da_lista_da_cmed(cmed):
    conta = m20.medir_cmed(cmed)
    assert (conta["apresentacoes"], conta["com_cap"], conta["sem_limite_por_ser_liberado"],
            conta["sem_cap_com_coluna_pmvg_menor_que_o_pf"]) == (4, 2, 1, 2)
    assert conta["marcadas_como_isentas"] == {"confaz_87": 1, "icms_zero": 0, "uma_das_duas": 1}
    assert conta["ean"] == {"sem_ean": 0, "eans_em_mais_de_uma_apresentacao": 1, "primeiro_ean_com_digito_verificador_errado": 0}
    json.dumps(conta)


def test_digito_do_ean():
    assert m20.ean_valido("7891234567895") and not m20.ean_valido("7891234567894")


def test_edicoes_por_ano_destino_e_formato():
    texto = pagina(("a", f"{CMED}/xls_conformidade_gov_20230704_135416984.xls/@@download/file"),
                   ("b", f"{CMED}/lista_pmvg_20260923_222937320.xlsx/@@download/file"),
                   ("c", f"{CMED}/pdf_conformidade_site_20260424_10462568.pdf/@@display-file/file"), ("d", "/anvisa/pagina"))
    assert m20.descrever_edicoes(texto) == {"2023": {"governo, xls": 1}, "2026": {"consumidor, pdf": 1, "governo, xlsx": 1}}
