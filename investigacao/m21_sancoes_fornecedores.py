"""Medição 21: sanções do CEIS e do CNEP, o cruzamento com os fornecedores visíveis e o que o mascaramento faz com a concentração.

Dois passos:

    python -m investigacao.m21_sancoes_fornecedores baixar   # rede: só o Portal da Transparência e o servidor de arquivos da CGU
    python -m investigacao.m21_sancoes_fornecedores medir    # sem rede, cerca de dois minutos

Os arquivos ficam em `dados/sancoes/`, fora do Git, com um manifesto de endereço, tamanho e SHA-256. O que já está no manifesto e bate com
ele não é pedido de novo; para outro dia, use outra pasta em --pasta. Dois pedidos por cadastro: a página, que diz a data do arquivo, e o
arquivo, que o portal redireciona para o servidor da CGU. A API do portal exige chave e não é usada. O dicionário de dados e os termos de
uso são pedidos uma vez só; se a página recusa o cliente, a recusa vai para o resultado e não há nova tentativa.

Compras.gov.br e Receita: nenhum pedido. Os registros de preço são os do cache das medições 5 e 6 e o cadastro é o de 2026-11 da medição 16,
com as mesmas regras de nome que o site usa (`observatorio/fornecedores.py`). Os registros não são amostra aleatória do acervo.

Sanções
-------
O cruzamento é o de `observatorio/sancoes.py`: só os fornecedores que já aparecem com nome são procurados nos cadastros. Quantos dos outros têm
sanção não é medido, de propósito. As situações dizem onde a data da compra cai em relação às datas da sanção, e não se a compra podia ser feita.

Concentração
------------
Quem lê o site só vê o fornecedor com nome. Para cada código e unidade com 20 preços ou mais, a medição compara a fatia do maior fornecedor
visível com a do maior de verdade, contado na memória com todos, e com a faixa em que ele pode estar para quem só vê os visíveis:

- no mínimo, a fatia do maior visível, se cada registro sem nome for de um fornecedor diferente, ou a de um registro só, se ninguém tem nome;
- no máximo, a maior entre essa fatia e a de todos os registros sem nome juntos, se forem de um só.

O site já publica quantos fornecedores distintos há em cada classe sem nome. Com isso a faixa fica mais estreita, e a medição traz as duas.
Fornecedor é o CNPJ completo, então filiais contam em separado. Na conta por valor só entra o grupo em que todo registro tem
quantidade: com um valor desconhecido, não dá para saber a fatia de ninguém. Os outros grupos são contados à parte.

O resultado traz contagens, proporções, cabeçalhos e as categorias da fonte. Nome e documento ficam só na leitura, e o passo `medir` para antes
de gravar se achar no texto o nome ou o documento de um fornecedor ou de um sancionado.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
import zipfile
from collections import Counter, defaultdict
from pathlib import Path

from investigacao import m16_fornecedores_da_pesquisa_de_precos as m16
from investigacao import privacidade as p
from investigacao.coleta import Coletor
from investigacao.comum import PASTA_DADOS, gravar, proporcao
from investigacao.documento import cnpj_valido, normalizar_documento, tem_formato_de_cpf
from investigacao.estatistica import MINIMO_PARA_REGRA
from investigacao.m20_referencias import quartis
from observatorio import gerar, precos
from observatorio import referencias as ref
from observatorio import sancoes as s

PASTA = PASTA_DADOS / "sancoes"
PORTAL = "https://portaldatransparencia.gov.br"
PAGINAS = {cadastro: f"{PORTAL}/download-de-dados/{cadastro.lower()}" for cadastro in s.CADASTROS}
DE_APOIO = {"dicionário de dados do CEIS": f"{PORTAL}/pagina-interna/603412-dicionario-de-dados-sancoes-ceis",
            "dicionário de dados do CNEP": f"{PORTAL}/pagina-interna/603414-dicionario-de-dados-sancoes-cnep",
            "termos de uso": f"{PORTAL}/termos-de-uso"}
DEZ_PONTOS = 0.10
ESFERA_DO_COMPRADOR = {"F": "FEDERAL", "E": "ESTADUAL", "M": "MUNICIPAL"}
FORA_DA_LISTA = "fora da lista conhecida"
# Abrangências que a própria fonte limita à esfera, ao poder ou ao órgão de quem aplicou a sanção.
LIMITADAS_A_ESFERA = ("Em todos os Poderes da Esfera do órgão sancionador", "Na Esfera e no Poder do órgão sancionador",
                      "No órgão sancionador")


class MedicaoParada(RuntimeError):
    """Algo que não pode ir para o resultado, ou uma conta que não fecha."""


# ---------- download ----------

def data_na_pagina(pagina: str, cadastro: str) -> str:
    """AAAAMMDD do arquivo que a página oferece. O endereço do download é montado com ela."""
    desenho = r'\{"ano" : "([0-9]{4})", "mes" : "([0-9]{2})", "dia" : "([0-9]{2})", "origem" :\s+"' + cadastro + '"'
    datas = set(re.findall(desenho, pagina))
    if len(datas) != 1:
        raise ref.ReferenciaInvalida(f"A página do {cadastro} não diz a data de um arquivo só")
    return "".join(datas.pop())


def _pagina(pasta: Path, cadastro: str) -> str:
    return (pasta / "paginas" / f"{cadastro.lower()}.html").read_text(encoding="utf-8")


def chamadas(coletor: Coletor, enderecos) -> dict[str, dict]:
    """A última chamada de rede a cada endereço, no registro que o coletor guarda fora do Git."""
    registro, enderecos = coletor.pasta / "_registro.jsonl", set(enderecos)
    linhas = registro.read_text(encoding="utf-8").splitlines() if registro.is_file() else []
    return {linha["url"]: linha for linha in map(json.loads, linhas) if linha["url"] in enderecos}


def baixar(pasta: Path, coletor: Coletor | None = None) -> None:
    coletor, manifesto = coletor or Coletor(), ref.ler_manifesto(pasta)
    for cadastro, endereco in PAGINAS.items():
        ref.trazer(pasta, f"paginas/{cadastro.lower()}.html", endereco, coletor, manifesto)
        dia = data_na_pagina(_pagina(pasta, cadastro), cadastro)
        ref.trazer(pasta, f"{dia}_{cadastro}.zip", f"{endereco}/{dia}", coletor, manifesto)
    ja_pedidos = chamadas(coletor, DE_APOIO.values())
    for numero, (nome, endereco) in enumerate(DE_APOIO.items(), 1):
        if endereco not in ja_pedidos:
            try:
                ref.trazer(pasta, f"paginas/apoio_{numero}.html", endereco, coletor, manifesto)
            except ref.FonteNaoEntregou as erro:
                print(f"{nome}: {erro}", file=sys.stderr)
    print(f"{len(manifesto)} arquivos em {pasta}", file=sys.stderr)


# ---------- os arquivos ----------

def descrever_bytes(caminho: Path) -> dict:
    with zipfile.ZipFile(caminho) as pacote:
        membro, = pacote.infolist()
        if membro.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise MedicaoParada(f"{caminho.name}: não é um zip íntegro")
        bruto = pacote.read(membro)
    try:
        bruto.decode("utf-8")
        utf8 = True
    except UnicodeDecodeError:
        utf8 = False
    return {"csv": membro.filename, "bytes_do_zip": caminho.stat().st_size, "bytes_do_csv": len(bruto), "e_utf8": utf8,
            "com_bom": bruto[:3] == b"\xef\xbb\xbf",
            "bytes_de_0x80_a_0x9f": sum(bruto.count(bytes([valor])) for valor in range(0x80, 0xA0)),
            "fim_de_linha": "CRLF" if bruto.count(b"\n") == bruto.count(b"\r\n") else "misto", "separador": ";"}


def forma_do_documento(texto: str) -> str:
    if cnpj_valido(texto):
        return "CNPJ válido"
    if "*" in texto:
        return "mascarado na fonte"
    if tem_formato_de_cpf(texto):
        return "11 dígitos, sem máscara"
    documento = normalizar_documento(texto)
    return "14 dígitos com verificador errado" if re.fullmatch(r"[0-9]{14}", documento) else f"{len(documento)} posições"


def _da_lista(valor: str, lista) -> str:
    return valor if valor in lista else "vazio" if not valor else FORA_DA_LISTA


def _em_ordem(contagem: Counter) -> dict:
    return dict(sorted(contagem.items(), key=lambda par: (-par[1], str(par[0]))))


def descrever_linhas(caminho: Path) -> dict:
    """Contagens de um dos arquivos. Só saem categorias da lista conhecida; texto livre vira conta de quantas linhas têm o quê."""
    contas = {campo: Counter() for campo in ("documento", "tipo", "abrangencia", "esfera", "inicio", "fim", "sem_fim", "com_fim", "vazios")}
    com_cpf, por_cnpj, sem_o_codigo = Counter(), Counter(), Counter()
    linhas_lidas = de_cnpj = terminadas = no_mesmo_dia = em_2099 = sem_uf = 0
    datas = []
    with s.abrir(caminho) as (cadastro, referencia, linhas):
        colunas = s.CABECALHO[cadastro]
        for campos in linhas:
            linhas_lidas += 1
            linha = dict(zip(colunas, campos))
            contas["vazios"].update(coluna for coluna, valor in linha.items() if not valor.strip())
            documento = linha["CPF OU CNPJ DO SANCIONADO"]
            contas["documento"][f'{forma_do_documento(documento)}, tipo de pessoa {_da_lista(linha["TIPO DE PESSOA"], ("F", "J"))}'] += 1
            if not cnpj_valido(documento):
                continue
            de_cnpj += 1
            por_cnpj[normalizar_documento(documento)] += 1
            sem_o_codigo[tuple(valor for coluna, valor in linha.items() if coluna != "CÓDIGO DA SANÇÃO")] += 1
            tipo, sem_fim = _da_lista(linha["CATEGORIA DA SANÇÃO"], s.TIPOS_DE_SANCAO), not linha["DATA FINAL SANÇÃO"]
            contas["tipo"][tipo] += 1
            contas["sem_fim" if sem_fim else "com_fim"][tipo] += 1
            contas["abrangencia"][_da_lista(linha["ABRAGÊNCIA DA SANÇÃO"], s.ABRANGENCIAS)] += 1
            contas["esfera"][_da_lista(linha["ESFERA ÓRGÃO SANCIONADOR"], s.ESFERAS)] += 1
            sem_uf += not linha["UF ÓRGÃO SANCIONADOR"]
            inicio = s._dia(linha["DATA INÍCIO SANÇÃO"], "início")
            datas.append(inicio)
            contas["inicio"][inicio[:4]] += 1
            if not sem_fim:
                fim = s._dia(linha["DATA FINAL SANÇÃO"], "fim")
                contas["fim"][fim[:4]] += 1
                terminadas += fim < referencia
                no_mesmo_dia += fim == inicio
                em_2099 += fim[:4] == "2099"
            com_cpf.update(coluna for coluna, valor in linha.items()
                           if coluna != "CPF OU CNPJ DO SANCIONADO" and s._CPF_NO_TEXTO.search(valor))
            com_cpf["razão social de firma individual"] += any(p.sinal_de_uma_pessoa(nome=linha[coluna]) for coluna in s.COLUNAS_DE_NOME)
    firmas = com_cpf.pop("razão social de firma individual", 0)
    com_data_final = sum(contas["fim"].values())
    return {
        "data_de_referencia": referencia, "colunas": list(colunas), "linhas": linhas_lidas,
        "documento_por_forma": _em_ordem(contas["documento"]), "parcela_de_cnpj_valido": proporcao(de_cnpj, linhas_lidas),
        "linhas_com_a_coluna_vazia": _em_ordem(contas["vazios"]),
        "so_cnpj_valido": {
            "linhas": de_cnpj, "cnpjs_distintos": len(por_cnpj), "cnpjs_basicos_distintos": len({cnpj[:8] for cnpj in por_cnpj}),
            "sancoes_por_cnpj": quartis(list(por_cnpj.values()), 0), "cnpjs_com_mais_de_uma": sum(1 for quantas in por_cnpj.values() if quantas > 1),
            "linhas_repetidas_com_outro_codigo": sum(quantas - 1 for quantas in sem_o_codigo.values()),
            "por_tipo_de_sancao": _em_ordem(contas["tipo"]), "por_abrangencia": _em_ordem(contas["abrangencia"]),
            "por_esfera_do_orgao": _em_ordem(contas["esfera"]), "sem_uf_do_orgao": sem_uf,
            "inicio": {"primeiro": min(datas), "ultimo": max(datas), "por_ano": dict(sorted(contas["inicio"].items()))},
            "data_final": {
                "ausente": de_cnpj - com_data_final, "parcela_ausente": proporcao(de_cnpj - com_data_final, de_cnpj),
                "ausente_por_tipo": _em_ordem(contas["sem_fim"]), "informada_por_tipo": _em_ordem(contas["com_fim"]),
                "por_ano": dict(sorted(contas["fim"].items())), "igual_ao_inicio": no_mesmo_dia, "em_2099": em_2099,
                "ja_passada_na_data_do_arquivo": terminadas, "parcela_ja_passada": proporcao(terminadas, com_data_final)},
            "firma_individual_na_razao_social": firmas,
            "linhas_com_11_digitos_no_formato_de_cpf_por_coluna": _em_ordem(com_cpf)}}


def licenca_declarada(paginas: list[str]) -> bool:
    return any(re.search(r"licen[cç]a|creative commons", pagina, re.I) for pagina in paginas)


# ---------- cruzamento ----------

def descrever_cruzamento(linhas: list[dict], serie: s.SerieDeSancoes) -> dict:
    """Quantos registros e fornecedores com nome caem em cada situação. Quem não tem nome só entra na conta de quantos são."""
    cruzamento = s.cruzar_sancoes(linhas, serie)
    linha_de = {linha["registro"]: linha for linha in linhas}
    com_nome = [linha for linha in linhas if linha["fornecedor_classe"] == p.PESSOA_JURIDICA]
    visiveis = {linha["fornecedor_documento"] for linha in com_nome}
    por_situacao, por_cadastro = {situacao: ([], set(), set()) for situacao in s.SITUACOES}, Counter()
    vigentes, alcance, anos, de_outra_esfera = Counter(), defaultdict(Counter), Counter(), 0
    for registro, data, situacao, sancao in cruzamento.encontradas:
        pares, registros, fornecedores = por_situacao[situacao]
        pares.append(registro)
        registros.add(registro)
        fornecedores.add(sancao.cnpj)
        por_cadastro[f"{sancao.cadastro}, {situacao}"] += 1
        if situacao in (s.VIGENTE, s.SEM_DATA_FIM):
            vigentes[(situacao, sancao.cadastro, sancao.tipo_sancao, sancao.abrangencia)] += 1
        if situacao == s.VIGENTE:
            anos[data[:4]] += 1
            comprador = ESFERA_DO_COMPRADOR.get(linha_de[registro]["esfera"])
            mesma = "esfera não informada" if None in (comprador, sancao.esfera_do_orgao) else (
                "mesma esfera" if comprador == sancao.esfera_do_orgao else "outra esfera")
            de_outra_esfera += mesma == "outra esfera" and sancao.abrangencia in LIMITADAS_A_ESFERA
            uf = linha_de[registro]["uf"]
            lugar = "UF não informada" if None in (uf, sancao.uf_do_orgao) else "mesma UF" if uf == sancao.uf_do_orgao else "outra UF"
            alcance[sancao.abrangencia][f"{mesma}, {lugar}"] += 1
    # A mesma empresa com outro CNPJ completo: o cruzamento não liga, e a conta diz quanto fica de fora.
    por_raiz = defaultdict(list)
    for sancao in serie.sancoes:
        por_raiz[sancao.cnpj[:8]].append(sancao)
    por_filial, da_filial, registros_da_filial = Counter(), set(), set()
    for linha in com_nome:
        for sancao in por_raiz.get(linha["fornecedor_documento"][:8], ()):
            if sancao.cnpj != linha["fornecedor_documento"]:
                por_filial[s.situacao_na_compra(linha["data"], sancao.data_inicio, sancao.data_fim)] += 1
                da_filial.add(linha["fornecedor_documento"])
                registros_da_filial.add(linha["registro"])
    com_sancao = set().union(*(fornecedores for _, _, fornecedores in por_situacao.values()))
    registros_com_sancao = set().union(*(registros for _, registros, _ in por_situacao.values()))
    return {
        "o_que_e": "só fornecedores que o site exibe com nome foram procurados nos cadastros; os outros são contados e mais nada",
        "registros": len(linhas), "registros_com_nome": cruzamento.com_nome, "registros_sem_nome_nao_procurados": cruzamento.sem_nome,
        "parcela_sem_nome": proporcao(cruzamento.sem_nome, len(linhas)), "compras_por_ano_com_nome": _anos(com_nome),
        "fornecedores_com_nome": len(visiveis), "fornecedores_com_registro_nos_cadastros": len(com_sancao),
        "parcela_dos_fornecedores": proporcao(len(com_sancao), len(visiveis)),
        "registros_de_fornecedor_com_sancao": len(registros_com_sancao),
        "por_situacao": {situacao: {"pares_de_registro_e_sancao": len(pares), "registros": len(registros), "fornecedores": len(fornecedores)}
                         for situacao, (pares, registros, fornecedores) in por_situacao.items()},
        "pares_por_cadastro_e_situacao": _em_ordem(por_cadastro),
        "vigentes_e_sem_data_fim": [{"situacao": situacao, "cadastro": cadastro, "tipo_sancao": tipo, "abrangencia": abrangencia, "pares": quantos}
                                    for (situacao, cadastro, tipo, abrangencia), quantos in sorted(
                                        vigentes.items(), key=lambda par: (-par[1], par[0]))],
        "vigentes_por_ano_da_compra": dict(sorted(anos.items())),
        "vigentes_limitadas_a_uma_esfera_que_nao_e_a_de_quem_comprou": de_outra_esfera,
        "vigentes_orgao_que_comprou_contra_o_que_sancionou": {
            abrangencia: _em_ordem(contagem) for abrangencia, contagem in sorted(alcance.items())},
        "sancao_so_de_outra_filial": {"fornecedores": len(da_filial), "fornecedores_sem_sancao_no_proprio_cnpj": len(da_filial - com_sancao),
                                      "registros": len(registros_da_filial), "pares_por_situacao": _em_ordem(por_filial)}}


def _anos(linhas: list[dict]) -> dict:
    return dict(sorted(Counter(linha["data"][:4] if linha["data"] else "sem data" for linha in linhas).items()))


# ---------- concentração ----------

def faixa_do_maior(visiveis: Counter, sem_nome: dict[str, Counter], menor_peso: int = 0) -> dict:
    """A fatia do maior fornecedor de um grupo: a que se vê, a de verdade e a faixa em que ela pode estar para quem só vê os visíveis.

    `visiveis` tem o peso por fornecedor, e `sem_nome`, o mesmo em cada classe mascarada. O peso é o número de registros ou o valor.
    `minimo` e `maximo` usam só o total sem nome; `minimo_com_distintos` e `maximo_com_distintos`, que só valem para registros, usam também
    quantos fornecedores distintos há em cada classe, que o site publica. `menor_peso` é o menos que um fornecedor sem nome pode ter: 1 na
    conta por registros e 0 na conta por valor, em que não há mínimo.
    """
    dos_visiveis, mascarado = sum(visiveis.values()), sum(sum(classe.values()) for classe in sem_nome.values())
    total = dos_visiveis + mascarado
    maior_visivel = max(visiveis.values(), default=0)
    maior_sem_nome = max((peso for classe in sem_nome.values() for peso in classe.values()), default=0)
    por_classe = [(sum(classe.values()), len(classe)) for classe in sem_nome.values() if classe]
    return {
        "sobre_os_visiveis": maior_visivel / dos_visiveis if dos_visiveis else None, "sobre_todos": maior_visivel / total,
        "de_verdade": max(maior_visivel, maior_sem_nome) / total, "maior_e_sem_nome": maior_sem_nome > maior_visivel,
        "parcela_sem_nome": mascarado / total,
        "minimo": max(maior_visivel, menor_peso) / total, "maximo": max(maior_visivel, mascarado) / total,
        "minimo_com_distintos": max([maior_visivel, *(-(-peso // distintos) for peso, distintos in por_classe)]) / total,
        "maximo_com_distintos": max([maior_visivel, *(peso - distintos + 1 for peso, distintos in por_classe)]) / total}


def _conferir_faixa(faixa: dict, com_distintos: bool) -> None:
    folga = 1e-9
    limites = [("minimo", "maximo"), *([("minimo_com_distintos", "maximo_com_distintos")] if com_distintos else [])]
    if not all(faixa[baixo] - folga <= faixa["de_verdade"] <= faixa[alto] + folga for baixo, alto in limites):
        raise MedicaoParada("A fatia de verdade ficou fora da faixa calculada")


def resumir_faixas(faixas: list[dict], com_distintos: bool) -> dict:
    com_visivel = [faixa for faixa in faixas if faixa["sobre_os_visiveis"] is not None]

    def largura(sufixo: str) -> dict:
        larguras = [faixa[f"maximo{sufixo}"] - faixa[f"minimo{sufixo}"] for faixa in faixas]
        return {"largura": quartis(larguras), "grupos_com_ate_10_pontos": sum(1 for valor in larguras if valor <= DEZ_PONTOS),
                "grupos_em_que_o_maior_visivel_e_com_certeza_o_maior": sum(
                    1 for faixa in faixas if faixa["sobre_todos"] > 0 and faixa[f"maximo{sufixo}"] == faixa["sobre_todos"])}
    return {
        "grupos": len(faixas), "grupos_sem_nenhum_visivel": len(faixas) - len(com_visivel),
        "parcela_sem_nome": quartis([faixa["parcela_sem_nome"] for faixa in faixas]),
        "maior_de_verdade": quartis([faixa["de_verdade"] for faixa in faixas]),
        "maior_visivel_sobre_todos": quartis([faixa["sobre_todos"] for faixa in faixas]),
        "maior_visivel_sobre_os_visiveis": quartis([faixa["sobre_os_visiveis"] for faixa in com_visivel]),
        "grupos_em_que_o_maior_nao_tem_nome": sum(1 for faixa in faixas if faixa["maior_e_sem_nome"]),
        "erro_da_fatia_sobre_os_visiveis": quartis([faixa["sobre_os_visiveis"] - faixa["de_verdade"] for faixa in com_visivel]),
        "grupos_em_que_ela_erra_mais_de_10_pontos": sum(
            1 for faixa in com_visivel if abs(faixa["sobre_os_visiveis"] - faixa["de_verdade"]) > DEZ_PONTOS),
        "faixa_so_com_o_total_sem_nome": largura(""),
        **({"faixa_com_os_distintos_que_o_site_publica": largura("_com_distintos")} if com_distintos else {})}


def pesos(linhas: list[dict], de_registro: dict[int, int], por_valor: bool) -> tuple[Counter, dict[str, Counter]]:
    """Peso por fornecedor distinto, com nome e sem. O fornecedor é o número de ordem de `fornecedores.py`: nenhum documento é usado."""
    visiveis, sem_nome = Counter(), defaultdict(Counter)
    for linha in linhas:
        peso = linha["preco"] * linha["quantidade"] if por_valor else 1
        classe = linha["fornecedor_classe"]
        (visiveis if classe == p.PESSOA_JURIDICA else sem_nome[classe])[de_registro[linha["registro"]]] += peso
    return visiveis, dict(sem_nome)


def medir_concentracao(linhas: list[dict], de_registro: dict[int, int]) -> dict:
    comparaveis = [linha for linha in linhas if precos.comparavel(linha)]
    grupos = [grupo for grupo in precos.por_grupo(comparaveis).values() if len(grupo) >= MINIMO_PARA_REGRA]
    saida = {"o_que_e": f"grupos de código e unidade com {MINIMO_PARA_REGRA} preços unitários ou mais; as fatias vão de 0 a 1",
             "registros_nos_grupos": sum(map(len, grupos))}
    for nome, por_valor in (("por_numero_de_registros", False), ("por_valor", True)):
        faixas = []
        for grupo in grupos:
            if por_valor and not all(linha["quantidade"] and linha["quantidade"] > 0 for linha in grupo):
                continue
            faixas.append(faixa_do_maior(*pesos(grupo, de_registro, por_valor), 0 if por_valor else 1))
            _conferir_faixa(faixas[-1], not por_valor)
        saida[nome] = resumir_faixas(faixas, not por_valor)
    saida["por_valor"]["grupos_fora_por_ter_registro_sem_quantidade"] = len(grupos) - saida["por_valor"]["grupos"]
    return saida


# ---------- medição ----------

# As formas em que um documento pode estar escrito. Cada uma acha o que as outras perdem: colado a letras, num endereço entre barras, com a
# pontuação de costume no meio de outro texto ou com pontuação incomum, mas solto.
_ESCRITAS = [re.compile(desenho) for desenho in (
    r"[0-9]+", r"[0-9A-Z]+", r"[0-9]{3}\.[0-9]{3}\.[0-9]{3}-[0-9]{2}", r"[0-9A-Z]{2}\.[0-9A-Z]{3}\.[0-9A-Z]{3}/[0-9A-Z]{4}-[0-9]{2}",
    r"[0-9A-Z][0-9A-Z./-]*")]


def documentos_em(texto: str) -> set[str]:
    """Tudo o que pode ser um documento no texto, sem pontuação."""
    return {normalizar_documento(trecho) for escrita in _ESCRITAS for trecho in escrita.findall(texto.upper())}


def conferir_sem_sancionados(texto: str, caminhos: list[Path]) -> None:
    """Para se o texto trouxer o nome ou o documento de algum sancionado, este com ou sem pontuação. A mensagem não diz qual."""
    maiusculo = texto.upper()
    documentos_no_texto = documentos_em(texto)
    for caminho in caminhos:
        with s.abrir(caminho) as (cadastro, _, linhas):
            posicoes = [s.CABECALHO[cadastro].index(coluna) for coluna in (*s.COLUNAS_DE_NOME, "NOME FANTASIA - CADASTRO RECEITA")]
            do_documento, pedacos, documentos = s.CABECALHO[cadastro].index("CPF OU CNPJ DO SANCIONADO"), set(), set()
            for campos in linhas:
                pedacos.update(campos[posicao].strip().upper() for posicao in posicoes)
                documentos.add(normalizar_documento(campos[do_documento]))
        com_documento = any(len(documento) >= m16.TAMANHO_MINIMO_PARA_VARRER for documento in documentos & documentos_no_texto)
        if com_documento or any(len(pedaco) >= m16.TAMANHO_MINIMO_PARA_VARRER and re.search(rf"(?<!\w){re.escape(pedaco)}(?!\w)", maiusculo)
               for pedaco in pedacos if pedaco in maiusculo):
            raise MedicaoParada("O resultado traria nome ou documento de um sancionado; nada foi gravado")


def medir(pasta: Path) -> None:
    manifesto = ref.ler_manifesto(pasta)
    nomes = {}
    for cadastro in s.CADASTROS:
        if not ref.integro(pasta, f"paginas/{cadastro.lower()}.html", manifesto):
            raise ref.ReferenciaInvalida("Falta uma página, ou ela não bate com o manifesto: rode o passo baixar")
        nomes[cadastro] = f"{data_na_pagina(_pagina(pasta, cadastro), cadastro)}_{cadastro}.zip"
    inicio = time.perf_counter()
    serie = s.montar(pasta, nomes.values())
    segundos = round(time.perf_counter() - inicio, 1)
    destino = pasta / "sancoes.json"
    s.salvar(serie, destino)
    if s.carregar(destino) != serie:
        raise MedicaoParada("A série gravada não é a que foi lida")

    da_rede = chamadas(Coletor(), [*DE_APOIO.values(), *(manifesto[nome]["url"] for nome in nomes.values())])
    arquivos = {}
    for cadastro, nome in nomes.items():
        guardado, pedido = manifesto[nome], da_rede.get(manifesto[nome]["url"], {})
        arquivos[cadastro] = {**{campo: guardado[campo] for campo in ("url", "tipo", "sha256", "coletado_em")},
                              "redireciona_para": next((valor for campo, valor in pedido.get("cabecalhos", {}).items()
                                                        if campo.lower() == "location"), None),
                              **descrever_bytes(pasta / nome), **descrever_linhas(pasta / nome)}

    carga, cadastro_do_cnpj, _ = gerar.entrada()
    tratados = gerar.tratar(carga, cadastro_do_cnpj)
    conteudo = {
        "tipo": "contagem dos arquivos inteiros de um dia e cruzamento com o cache; as compras do cache não são amostra aleatória",
        "coleta_dos_arquivos": [limite(manifesto[nome]["coletado_em"] for nome in nomes.values()) for limite in (min, max)],
        "licenca": {"declarada_na_pagina_de_download": licenca_declarada([_pagina(pasta, cadastro) for cadastro in s.CADASTROS]),
                    "paginas_de_apoio": {nome: {"url": endereco, "status": da_rede.get(endereco, {}).get("status")}
                                         for nome, endereco in DE_APOIO.items()}},
        "arquivos": arquivos,
        "leitura_do_modulo": {"segundos": segundos, "sancoes_guardadas": len(serie.sancoes), "bytes_do_json": destino.stat().st_size,
                              "contagem": {arquivo["cadastro"]: arquivo["contagem"] for arquivo in serie.arquivos}},
        "cruzamento": {"cadastro_do_cnpj": tratados.cadastro, **descrever_cruzamento(tratados.linhas, serie)},
        "concentracao": medir_concentracao(tratados.linhas, tratados.fornecedores.de_registro),
        "ressalvas": [
            s.RESSALVA,
            "Os registros são os que as medições 5 e 6 leram: dois códigos inteiros e a primeira página dos outros. As proporções valem para eles.",
            "O casamento é pelo CNPJ completo. A sanção de outra filial da mesma empresa é contada à parte.",
            "Quantos fornecedores sem nome têm sanção não foi medido, de propósito.",
            "Na concentração, fornecedor é o CNPJ completo, e cada registro sem identificador único conta como um fornecedor."]}
    texto = json.dumps(conteudo, ensure_ascii=False)
    m = m16.medicao_sem_rede()
    m16.conferir_sem_identificadores(texto, m16.agrupar_fornecedores(m16.ler_registros(m)["registros"]))
    conferir_sem_sancionados(texto, [pasta / nome for nome in nomes.values()])
    gravar("m21_sancoes_fornecedores", __doc__.splitlines()[0], m, conteudo)


def main(argumentos: list[str] | None = None) -> int:
    leitor = argparse.ArgumentParser(prog="python -m investigacao.m21_sancoes_fornecedores", description=__doc__.splitlines()[0])
    leitor.add_argument("passo", choices=("baixar", "medir"))
    leitor.add_argument("--pasta", type=Path, default=PASTA, help="pasta dos arquivos das fontes (padrão: dados/sancoes)")
    opcoes = leitor.parse_args(argumentos)
    try:
        {"baixar": baixar, "medir": medir}[opcoes.passo](opcoes.pasta)
    except (ref.ReferenciaInvalida, ref.FonteNaoEntregou, s.SancaoInvalida, MedicaoParada, m16.MedicaoInterrompida) as erro:
        print(erro, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
