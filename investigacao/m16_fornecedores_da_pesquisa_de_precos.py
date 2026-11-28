"""Medição 16: fornecedores da pesquisa de preços cruzados com o cadastro do CNPJ de 2026-11.

Três passos, na ordem. Os dois primeiros não dependem um do outro e podem rodar ao mesmo tempo:

    python -m investigacao.m16_fornecedores_da_pesquisa_de_precos conferir   # sem rede: natureza e opção pelo MEI, nos arquivos em disco
    python -m investigacao.m16_fornecedores_da_pesquisa_de_precos socios     # rede: os 10 arquivos de sócios em fluxo, sem gravar
    python -m investigacao.m16_fornecedores_da_pesquisa_de_precos resultado  # sem rede: classes, motivos e efeito nos preços

Os registros de preço são os que as medições 5 e 6 leram da pesquisa de preços, relidos só do
cache: os dois códigos da prova inteiros, a primeira página dos códigos sorteados e dos materiais
por PDM (medição 5) e os 10 primeiros registros dos PDMs sorteados (medição 6). A chave do
registro é `idItemCompra`: `idCompraItem` se repete quando o mesmo item da compra tem mais de um
fornecedor. Os arquivos do CNPJ são os de 2026-11, baixados e conferidos pela medição 15.

A pesquisa de preços não informa natureza jurídica nem tipo de pessoa. Os sinais de uma pessoa só
são o cadastro (natureza, opção pelo MEI, quadro de sócios, CNPJ básico repetido) e o formato da
razão social, pela regra de `privacidade.py`.

Os intermediários ficam em `dados/cnpj/2026-11/`, fora do Git, e guardam CNPJs básicos. O
resultado versionado é só agregado, e o passo 'resultado' para antes de gravar se encontrar nele
o documento, a raiz do CNPJ ou a razão social de algum fornecedor. Nenhum passo imprime razão
social, nome de sócio, CPF ou CNPJ.
"""
from __future__ import annotations

import json
import re
import sys
import time
from collections import Counter, defaultdict

from investigacao import estatistica
from investigacao import m15_cruzamento_do_cnpj as m15
from investigacao import privacidade as p
from investigacao.cadastro_cnpj import TETO_DE_REPETIDOS, ArquivoInvalido, Vistos, ler_empresas, ler_simples
from investigacao.coleta import Coletor, ErroDeColeta
from investigacao.comum import PASTA_RESULTADOS, PRECO_MATERIAL, Medicao, gravar
from investigacao.documento import cnpj_valido, normalizar_documento, tem_formato_de_cpf
from investigacao.m05_precos import (MAIOR_DESCONTO, NAO_CONFIRMADO, PRECO_UNITARIO, CriterioDesconhecido, baixar_precos,
                                     classe_do_criterio)
from investigacao.texto import sem_acentos

MedicaoInterrompida = m15.MedicaoInterrompida
CONFERENCIA = m15.PASTA_DO_MES / "precos_conferencia.json"
SOCIOS = m15.PASTA_DO_MES / "precos_socios.json"
M05 = PASTA_RESULTADOS / "m05_precos.json"
M06 = PASTA_RESULTADOS / "m06_volume_da_pesquisa_de_precos.json"
M14 = PASTA_RESULTADOS / "m14_arquivos_do_cnpj.json"
M15 = PASTA_RESULTADOS / "m15_cruzamento_do_cnpj.json"
TAMANHO_DA_PAGINA_DA_M06 = 10

# Forma do identificador do fornecedor (niFornecedor), pela regra de documento.py.
CNPJ_NUMERICO = "CNPJ válido numérico"
CNPJ_ALFANUMERICO = "CNPJ válido alfanumérico"
CPF = "CPF (11 dígitos)"
MASCARADO_NA_FONTE = "mascarado na fonte"
VAZIO = "vazio"
OUTRO = "outro"
FORMAS = (CNPJ_NUMERICO, CNPJ_ALFANUMERICO, CPF, MASCARADO_NA_FONTE, VAZIO, OUTRO)
FORMAS_DE_CNPJ = frozenset({CNPJ_NUMERICO, CNPJ_ALFANUMERICO})
# Texto fixo que a fonte põe no lugar do documento. Não identifica ninguém e pode ir para o resultado.
MARCADORES = {"ESTRANGEIRO": "a palavra ESTRANGEIRO no lugar do documento"}

# Grupo do motivo do mascaramento, do ponto de vista de quem lê o resultado.
VISIVEL = "visível"
PELO_CADASTRO = "cadastro"
PELA_RAZAO_SOCIAL = "razão social (o cadastro exibiria)"
FORA_DA_BASE = "fora da base do CNPJ"
REPETIDO = "CNPJ básico repetido em Empresas"
GRUPO_DA_FORMA = {CPF: "CPF", MASCARADO_NA_FONTE: "mascarado na fonte", VAZIO: "identificador vazio",
                  OUTRO: "identificador em outro formato"}
GRUPOS = (VISIVEL, PELO_CADASTRO, PELA_RAZAO_SOCIAL, FORA_DA_BASE, REPETIDO, *GRUPO_DA_FORMA.values())
CRITERIOS = (PRECO_UNITARIO, MAIOR_DESCONTO, NAO_CONFIRMADO)
_ANO = re.compile(r"[0-9]{4}")
# Razão social curta demais colide com palavras comuns do resultado; documento curto, com números.
TAMANHO_MINIMO_PARA_VARRER = 8


def _sem_rede(*args, **kwargs):
    raise MedicaoInterrompida("Os registros da pesquisa de preços precisam estar no cache; esta leitura não usa a rede")


def medicao_sem_rede() -> Medicao:
    return Medicao(Coletor(transporte=_sem_rede, transporte_em_fluxo=_sem_rede))


# ---------- registros de preço, só do cache ----------

def juntar_registros(lotes) -> dict:
    """Junta os lotes (origem, registros) pela chave `idItemCompra`.

    O mesmo registro em duas consultas (um PDM e um código, ou duas páginas) conta uma vez. Registro
    sem chave inteira, ou a mesma chave com outro conteúdo, para a medição: aí a chave não é a que
    os dados mostraram em 28/11/2026.
    """
    registros: dict[int, dict] = {}
    linhas, consultas, chaves = Counter(), Counter(), defaultdict(set)
    for origem, lote in lotes:
        consultas[origem] += 1
        for registro in lote:
            chave = registro.get("idItemCompra")
            if not isinstance(chave, int) or isinstance(chave, bool):
                raise MedicaoInterrompida("Registro de preço sem idItemCompra inteiro")
            if chave in registros and registros[chave] != registro:
                raise MedicaoInterrompida("Dois registros de preço com o mesmo idItemCompra e conteúdo diferente")
            registros[chave] = registro
            linhas[origem] += 1
            chaves[origem].add(chave)
    itens = Counter(registro.get("idCompraItem") for registro in registros.values()
                    if registro.get("idCompraItem") not in (None, ""))
    return {"registros": registros, "linhas": sum(linhas.values()),
            "itens_de_compra_com_mais_de_um_registro": sum(1 for n in itens.values() if n > 1),
            "por_origem": {origem: {"codigos_ou_pdms": consultas[origem], "linhas": linhas[origem],
                                    "registros_distintos": len(chaves[origem])} for origem in consultas}}


def ler_registros(m: Medicao | None = None) -> dict:
    """Registros que as medições 5 e 6 leram da pesquisa de preços, pelas listas dos resultados versionados.

    Sem `m`, lê só do cache: registro que falta no cache para a medição em vez de ir à rede.
    """
    m = m or medicao_sem_rede()
    m05 = json.loads(M05.read_text(encoding="utf-8"))
    m06 = json.loads(M06.read_text(encoding="utf-8"))
    lotes = [("medição 5: códigos da prova, inteiros", baixar_precos(m, linha["codigo"]))
             for linha in m05["codigos_da_prova"]]
    lotes += [("medição 5: códigos sorteados, primeira página", baixar_precos(m, linha["codigo"], paginas=1))
              for linha in m05["codigos_sorteados"]["codigos"]]
    lotes += [("medição 5: materiais por PDM, primeira página",
               baixar_precos(m, linha["pdm"], paginas=1, tipo="codigoPdm"))
              for linha in m05["materiais_variados_por_pdm"] if linha.get("pdm")]
    lotes += [("medição 6: PDMs sorteados, 10 primeiros registros",
               m.json(PRECO_MATERIAL, {"tipo": "codigoPdm", "codigo": linha["pdm"], "pagina": 1,
                                       "tamanhoPagina": TAMANHO_DA_PAGINA_DA_M06})["resultado"])
              for linha in m06["pdms"] if linha["status"] == 200]
    lidos = juntar_registros(lotes)
    lidos["medicao"] = m
    return lidos


# ---------- identificador e fornecedores ----------

def forma_do_identificador(valor) -> str:
    """CNPJ válido (numérico ou alfanumérico), CPF, mascarado na fonte, vazio ou outro.

    Pela regra de documento.py: o CNPJ precisa do dígito verificador certo; CPF é qualquer
    sequência de 11 dígitos. 14 dígitos com verificador errado ficam em "outro".
    """
    normalizado = normalizar_documento(valor)
    if not normalizado.strip():
        return VAZIO
    if "*" in normalizado:
        return MASCARADO_NA_FONTE
    if cnpj_valido(normalizado):
        return CNPJ_NUMERICO if normalizado.isdigit() else CNPJ_ALFANUMERICO
    if tem_formato_de_cpf(normalizado):
        return CPF
    return OUTRO


def descrever_outro(valor) -> str:
    """O desenho de um identificador fora dos formatos conhecidos, sem o conteúdo: 9 para dígito,
    A para letra, x para o resto. Marcador fixo da fonte sai pelo nome."""
    normalizado = normalizar_documento(valor)
    if normalizado in MARCADORES:
        return MARCADORES[normalizado]
    desenho = "".join("9" if c in "0123456789" else "A" if "A" <= c <= "Z" else "x" for c in normalizado)
    return f"{len(normalizado)} posições: {desenho}"


def identifica_um_fornecedor(documento: str) -> bool:
    """Vazio, mascarado na fonte e marcador fixo (ESTRANGEIRO) servem a muitos fornecedores: não dão
    para juntar registros num fornecedor só."""
    return forma_do_identificador(documento) not in (VAZIO, MASCARADO_NA_FONTE) and documento not in MARCADORES


def agrupar_fornecedores(registros: dict) -> dict:
    """Fornecedores pelo identificador normalizado, com as razões sociais (só na memória) e os registros.

    Identificador que não aponta um fornecedor só (`identifica_um_fornecedor`) não junta registros:
    cada registro vira um fornecedor, com a chave `documento#idItemCompra`. O documento fica em
    `dados["documento"]`.
    """
    fornecedores: dict[str, dict] = {}
    for chave, registro in sorted(registros.items()):
        documento = normalizar_documento(registro.get("niFornecedor"))
        unico = identifica_um_fornecedor(documento)
        dados = fornecedores.setdefault(documento if unico else f"{documento}#{chave}", {
            "documento": documento, "forma": forma_do_identificador(documento), "identificador_unico": unico,
            "nomes": set(), "registros": []})
        dados["nomes"].add(str(registro.get("nomeFornecedor") or "").strip())
        dados["registros"].append(chave)
    return fornecedores


def interesse(fornecedores: dict) -> set[str]:
    """CNPJs básicos dos fornecedores com CNPJ válido."""
    return {dados["documento"][:8] for dados in fornecedores.values() if dados["forma"] in FORMAS_DE_CNPJ}


def _nome_comparavel(nome: str) -> str:
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", sem_acentos(nome).upper()).split())


def _mais_mascarada(classes: set[str]) -> str:
    """PESSOA_JURIDICA só quando todas são; senão, a primeira mascarada na ordem de MASCARADOS."""
    return next((c for c in p.MASCARADOS if c in classes), p.PESSOA_JURIDICA)


def _cadastro(basico: str, natureza: dict, opcao_mei: dict, socios: dict, repetidos) -> p.Cadastro:
    quadro = socios.get(basico)
    return p.Cadastro(natureza=natureza.get(basico), mei=opcao_mei.get(basico) == "S",
                      socios=tuple(quadro) if quadro is not None else None, repetido=basico in repetidos)


def classe_do_fornecedor(dados: dict, natureza: dict, opcao_mei: dict, socios: dict, repetidos) -> dict:
    """Classe, grupo do motivo e motivo de um fornecedor, pela regra de 28/11/2026.

    Com CNPJ válido, vale `m15._classe_final`: o cadastro e a razão social de cada registro, e o
    fornecedor fica mascarado se qualquer registro dele ficar. Sem CNPJ válido, vale
    `privacidade.classificar_fornecedor` sem cadastro, e nada é exibido.
    """
    documento = dados["documento"]
    if dados["forma"] not in FORMAS_DE_CNPJ:
        classe = _mais_mascarada({p.classificar_fornecedor(documento, nome) for nome in dados["nomes"]})
        if classe == p.PESSOA_JURIDICA:
            raise MedicaoInterrompida("Fornecedor sem CNPJ válido classificado como pessoa jurídica")
        grupo = GRUPO_DA_FORMA[dados["forma"]]
        return {"classe": classe, "grupo": grupo, "motivo": grupo, "so_cadastro": None, "pela_razao_social": None}
    cadastro = _cadastro(documento[:8], natureza, opcao_mei, socios, repetidos)
    classe, motivo, so_cadastro, _ = m15._classe_final(documento, cadastro, {(None, nome) for nome in dados["nomes"]})
    if classe == p.PESSOA_JURIDICA:
        grupo = VISIVEL
    elif so_cadastro == p.PESSOA_JURIDICA:
        grupo = PELA_RAZAO_SOCIAL
    elif cadastro.repetido:
        grupo = REPETIDO
    elif cadastro.natureza is None and not cadastro.mei:
        grupo = FORA_DA_BASE
    else:
        grupo = PELO_CADASTRO
    # Passo 4 da regra, só a razão social, como a prova de conceito faz hoje.
    pela_razao_social = _mais_mascarada({p.classificar_fornecedor(documento, nome) for nome in dados["nomes"]})
    return {"classe": classe, "grupo": grupo, "motivo": motivo, "so_cadastro": so_cadastro,
            "pela_razao_social": pela_razao_social}


# ---------- medição ----------

def _ordenado(contagem: Counter) -> dict:
    return dict(sorted(contagem.items(), key=lambda par: (-par[1], str(par[0]))))


def _ano(registro: dict) -> str:
    ano = str(registro.get("dataCompra") or "")[:4]
    return ano if _ANO.fullmatch(ano) else "sem data"


def _parcela(parte: int, total: int) -> float | None:
    return round(parte / total, 4) if total else None


def medir(lidos: dict, fornecedores: dict, natureza: dict, opcao_mei: dict, socios: dict,
          repetidos=frozenset()) -> tuple[dict, dict]:
    """Formato do identificador, classes, motivos e efeito nos registros de preço, só em contagens.

    Devolve o resultado agregado e, à parte, a classe de cada fornecedor pela chave de
    `agrupar_fornecedores`, que serve só para conferência e nunca vai para o resultado. Onde o
    identificador não aponta um fornecedor só, cada registro conta como um fornecedor.
    """
    registros = lidos["registros"]
    formas = {forma: {"fornecedores": 0, "registros": 0} for forma in FORMAS}
    sem_identificador_unico = Counter()
    outros, classes, grupos, motivos = Counter(), Counter(), Counter(), Counter()
    registros_por_grupo, registros_por_motivo = Counter(), Counter()
    pela_razao_social_contra_cadastro = Counter()
    sinal = Counter()
    nomes = Counter()
    por_criterio = {criterio: Counter() for criterio in CRITERIOS}
    por_ano: dict[str, Counter] = defaultdict(Counter)
    fora_por_ano, cnpj_por_ano, fora_por_ultimo_ano = Counter(), Counter(), Counter()
    por_codigo: dict = defaultdict(Counter)
    classe_de = {}
    for chave_do_fornecedor, dados in sorted(fornecedores.items()):
        quantos = len(dados["registros"])
        formas[dados["forma"]]["fornecedores"] += 1
        formas[dados["forma"]]["registros"] += quantos
        if not dados["identificador_unico"]:
            sem_identificador_unico[dados["forma"] if dados["documento"] not in MARCADORES
                                    else descrever_outro(dados["documento"])] += quantos
        if dados["forma"] == OUTRO:
            outros[descrever_outro(dados["documento"])] += quantos
        r = classe_do_fornecedor(dados, natureza, opcao_mei, socios, repetidos)
        classe_de[chave_do_fornecedor] = r["classe"]
        classes[r["classe"]] += 1
        grupos[r["grupo"]] += 1
        registros_por_grupo[r["grupo"]] += quantos
        motivos[(r["classe"], r["grupo"], r["motivo"])] += 1
        registros_por_motivo[(r["classe"], r["grupo"], r["motivo"])] += quantos
        if dados["forma"] in FORMAS_DE_CNPJ:
            pela_razao_social_contra_cadastro[f"{r['pela_razao_social']} -> {r['classe']}"] += 1
            com_sinal = {nome: p.sinal_de_uma_pessoa(nome=nome) is not None for nome in dados["nomes"]}
            if any(com_sinal.values()):
                sinal["fornecedores_com_o_sinal"] += 1
                if r["so_cadastro"] != p.PESSOA_JURIDICA:
                    sinal["o_cadastro_ja_mascarava"] += 1
                else:
                    sinal["so_a_razao_social_mascarou"] += 1
                    sinal["registros_dos_que_so_a_razao_social_mascarou"] += quantos
            if len(dados["nomes"]) > 1:
                nomes["fornecedores"] += 1
                nomes["registros"] += quantos
                # Visível com mais de uma razão social: o site teria de escolher qual nome mostrar.
                nomes["visiveis"] += r["classe"] == p.PESSOA_JURIDICA
                nomes["depois_de_tirar_acento_pontuacao_e_caixa"] += len({_nome_comparavel(n) for n in dados["nomes"]}) > 1
                nomes["com_sinal_em_uma_razao_social_e_nao_em_outra"] += len(set(com_sinal.values())) > 1
                nomes["maximo_de_razoes_sociais_por_fornecedor"] = max(nomes["maximo_de_razoes_sociais_por_fornecedor"],
                                                                       len(dados["nomes"]))
        anos = set()
        for chave in dados["registros"]:
            registro = registros[chave]
            criterio, ano = classe_do_criterio(registro), _ano(registro)
            anos.add(ano)
            por_criterio[criterio][r["classe"]] += 1
            por_ano[ano][r["classe"]] += 1
            if dados["forma"] in FORMAS_DE_CNPJ:
                cnpj_por_ano[ano] += 1
                fora_por_ano[ano] += r["grupo"] == FORA_DA_BASE
            codigo = registro.get("codigoItemCatalogo")
            if criterio == PRECO_UNITARIO and codigo not in (None, ""):
                por_codigo[codigo]["precos"] += 1
                por_codigo[codigo]["mascarados"] += r["classe"] != p.PESSOA_JURIDICA
        if r["grupo"] == FORA_DA_BASE:
            fora_por_ultimo_ano[max((a for a in anos if a != "sem data"), default="sem data")] += 1

    total_de_registros = sum(len(d["registros"]) for d in fornecedores.values())
    if total_de_registros != len(registros):
        raise MedicaoInterrompida("A soma dos registros por fornecedor difere do total de registros")
    mascarados = total_de_registros - sum(por_criterio[c][p.PESSOA_JURIDICA] for c in CRITERIOS)
    unitarios = sum(por_criterio[PRECO_UNITARIO].values())
    unitarios_mascarados = unitarios - por_criterio[PRECO_UNITARIO][p.PESSOA_JURIDICA]
    parcelas = sorted(c["mascarados"] / c["precos"] for c in por_codigo.values()
                      if c["precos"] >= estatistica.MINIMO_PARA_REGRA)
    return {
        "identificador_do_fornecedor": {
            "regra": "documento.py: CNPJ com dígito verificador conferido, numérico ou alfanumérico; CPF é qualquer "
                     "sequência de 11 dígitos; '*' no documento é mascarado na fonte; o resto é 'outro'",
            "por_forma": formas,
            "outro_por_desenho_em_registros": _ordenado(outros),
            "sem_identificador_unico": {
                "regra": "vazio, mascarado na fonte e marcador fixo não apontam um fornecedor só: cada registro conta "
                         "como um fornecedor",
                "registros": _ordenado(sem_identificador_unico),
            },
        },
        "fornecedores": {
            "distintos": len(fornecedores),
            "visiveis": classes[p.PESSOA_JURIDICA],
            "mascarados": len(fornecedores) - classes[p.PESSOA_JURIDICA],
            "por_classe": _ordenado(classes),
            "por_grupo_do_motivo": {grupo: {"fornecedores": grupos[grupo], "registros": registros_por_grupo[grupo]}
                                    for grupo in GRUPOS if grupos[grupo]},
            "por_motivo": [{"classe": classe, "grupo": grupo, "motivo": motivo, "fornecedores": n,
                            "registros": registros_por_motivo[(classe, grupo, motivo)]}
                           for (classe, grupo, motivo), n in sorted(motivos.items(), key=lambda par: (-par[1], par[0]))],
        },
        "razao_social": {
            "por_que": "a pesquisa de preços não informa natureza jurídica: além do cadastro, a razão social é o único "
                       "sinal de uma pessoa só que a compra dá (raiz do CNPJ no começo ou 11 dígitos no fim)",
            **{chave: sinal[chave] for chave in ("fornecedores_com_o_sinal", "o_cadastro_ja_mascarava",
                                                 "so_a_razao_social_mascarou",
                                                 "registros_dos_que_so_a_razao_social_mascarou")},
            "fornecedores_com_mais_de_uma_razao_social": {
                chave: nomes[chave] for chave in ("fornecedores", "registros", "visiveis",
                                                  "depois_de_tirar_acento_pontuacao_e_caixa",
                                                  "com_sinal_em_uma_razao_social_e_nao_em_outra",
                                                  "maximo_de_razoes_sociais_por_fornecedor")},
            "classe_so_pela_razao_social_contra_classe_com_o_cadastro": _ordenado(pela_razao_social_contra_cadastro),
        },
        "registros_de_preco": {
            "distintos": total_de_registros,
            "com_fornecedor_visivel": total_de_registros - mascarados,
            "com_fornecedor_mascarado": mascarados,
            "parcela_mascarada": _parcela(mascarados, total_de_registros),
            "por_classe_do_fornecedor": _ordenado(sum(por_criterio.values(), Counter())),
            "por_criterio_de_julgamento": {criterio: _ordenado(por_criterio[criterio]) for criterio in CRITERIOS},
            "preco_unitario": {"registros": unitarios, "com_fornecedor_mascarado": unitarios_mascarados,
                               "parcela_mascarada": _parcela(unitarios_mascarados, unitarios)},
            "por_ano_da_compra": {ano: _ordenado(por_ano[ano]) for ano in sorted(por_ano)},
            "codigos_com_pelo_menos_20_precos_unitarios": {
                "codigos": len(parcelas),
                "parcela_mascarada_minima": round(parcelas[0], 4) if parcelas else None,
                "parcela_mascarada_mediana": round(estatistica.quantil(parcelas, 0.5), 4) if parcelas else None,
                "parcela_mascarada_maxima": round(parcelas[-1], 4) if parcelas else None,
                "com_mais_da_metade_mascarada": sum(1 for x in parcelas if x > 0.5),
                "sem_nenhum_mascarado": sum(1 for x in parcelas if x == 0),
            },
        },
        "fora_da_base_por_ano_da_compra": {
            "registros": {ano: {"fora_da_base": fora_por_ano[ano], "com_cnpj_valido": cnpj_por_ano[ano]}
                          for ano in sorted(cnpj_por_ano)},
            "fornecedores_pelo_ano_da_compra_mais_recente": dict(sorted(fora_por_ultimo_ano.items())),
        },
    }, classe_de


def classes_do_cadastro(fornecedores: dict, natureza: dict, opcao_mei: dict, socios: dict, repetidos) -> dict:
    """Os agregados da medição 15 (por natureza, MEI, quadro de sócios, classe só pelo cadastro) para os
    fornecedores com CNPJ válido. Sem natureza informada, a comparação com a natureza da fonte sai."""
    amostra = {"linhas": 0, "fornecedores": {
        dados["documento"]: {"registros": {(None, nome) for nome in dados["nomes"]}, "naturezas": {None},
                             "linhas": len(dados["registros"]), "tipos": {"não informado"}}
        for dados in fornecedores.values() if dados["forma"] in FORMAS_DE_CNPJ}}
    classes = m15.classificar_amostra(amostra, natureza, opcao_mei, socios, repetidos=frozenset(repetidos))
    for chave in ("natureza_da_fonte_contra_a_do_cadastro", "naturezas_que_mudaram",
                  "classe_pela_natureza_da_fonte_contra_classe_so_pelo_cadastro", "linhas_da_amostra_por_classe"):
        classes.pop(chave)
    return classes


def formas_escritas(documento: str, forma: str) -> set[str]:
    """O documento como pode aparecer escrito: sem pontuação e, para CNPJ e CPF, com a pontuação de
    costume. Do CNPJ, também a raiz, com e sem pontos."""
    escritas = {documento}
    if forma in FORMAS_DE_CNPJ:
        raiz = f"{documento[:2]}.{documento[2:5]}.{documento[5:8]}"
        escritas |= {documento[:8], raiz, f"{raiz}/{documento[8:12]}-{documento[12:]}"}
    elif forma == CPF:
        escritas.add(f"{documento[:3]}.{documento[3:6]}.{documento[6:9]}-{documento[9:]}")
    return escritas


def conferir_sem_identificadores(texto: str, fornecedores: dict) -> None:
    """Para se o texto trouxer o documento, a raiz do CNPJ ou a razão social de algum fornecedor.

    O documento é procurado sem pontuação e com a de costume (`formas_escritas`); a razão social,
    sem diferenciar maiúsculas. Pedaços com menos de TAMANHO_MINIMO_PARA_VARRER caracteres e os
    marcadores fixos da fonte ficam de fora. A mensagem não diz qual pedaço apareceu.
    """
    maiusculo = texto.upper()
    for dados in fornecedores.values():
        pedacos = {nome.upper() for nome in dados["nomes"]}
        if dados["documento"] not in MARCADORES:
            pedacos |= formas_escritas(dados["documento"], dados["forma"])
        if any(len(pedaco) >= TAMANHO_MINIMO_PARA_VARRER and pedaco in maiusculo for pedaco in pedacos):
            raise MedicaoInterrompida("O resultado traria documento, raiz de CNPJ ou razão social de um fornecedor; "
                                      "nada foi gravado")


# ---------- passos ----------

def conferir() -> None:
    """Natureza e opção pelo MEI dos CNPJs básicos dos fornecedores, nos arquivos de 2026-11 em disco.

    Confere o SHA-256 de cada arquivo e o número de linhas e de repetidos contra a medição 15.
    """
    manifesto = m15._ler_json(m15.MANIFESTO, "baixar da medição 15")
    inicio = time.perf_counter()
    lidos = ler_registros()
    fornecedores = agrupar_fornecedores(lidos["registros"])
    basicos = interesse(fornecedores)
    repetidos_em_empresas = Vistos(TETO_DE_REPETIDOS, rotulo="em Empresas")
    empresas = m15._ler_grupo(manifesto, "Empresas", ler_empresas, basicos, repetidos_em_empresas)
    simples = m15._ler_grupo(manifesto, "Simples", ler_simples, basicos, Vistos(None, rotulo="no Simples"))
    leiaute = json.loads(M15.read_text(encoding="utf-8"))["leiaute"]
    conferido = {"linhas_de_empresas": empresas["perfil"]["linhas"] == leiaute["Empresas"]["linhas"],
                 "repetidos_em_empresas": empresas["cnpjs_basicos_repetidos"] == leiaute["Empresas"]["cnpjs_basicos_repetidos"],
                 "linhas_do_simples": simples["perfil"]["linhas"] == leiaute["Simples"]["linhas"]}
    if not all(conferido.values()):
        raise MedicaoInterrompida(f"Os arquivos em disco não batem com a medição 15: {conferido}")
    m15._gravar_json(CONFERENCIA, {
        "mes": m15.MES, "feito_em": m15._agora(), "segundos": round(time.perf_counter() - inicio, 1),
        "memoria": m15.memoria(), "registros": len(lidos["registros"]), "interesse": sorted(basicos),
        "natureza": empresas["valores"], "opcao_mei": simples["valores"],
        "basicos_repetidos_em_empresas": sorted(repetidos_em_empresas.basicos_repetidos),
        "conferido_contra_a_medicao_15": conferido,
        "arquivos": [{k: a[k] for k in ("nome", "segundos", "sha256_confere")}
                     for a in empresas["arquivos"] + simples["arquivos"]],
    })
    print(f"{len(lidos['registros'])} registros de preço, {len(fornecedores)} fornecedores, {len(basicos)} CNPJs "
          f"básicos; {len(empresas['valores'])} em Empresas, {len(simples['valores'])} no Simples; "
          f"{round(time.perf_counter() - inicio, 1)} s, memória {m15.memoria()}.", file=sys.stderr)


def socios() -> None:
    """Sócios dos CNPJs básicos dos fornecedores, lidos em fluxo (10 requisições à Receita), sem gravar o arquivo."""
    manifesto = m15._ler_json(m15.MANIFESTO, "baixar da medição 15")
    basicos = interesse(agrupar_fornecedores(ler_registros()["registros"]))
    leitura = m15.ler_socios(manifesto, frozenset(basicos))
    m15._gravar_json(SOCIOS, {"mes": m15.MES, "feito_em": m15._agora(), "interesse": sorted(basicos), **leitura})


def resultado() -> None:
    conferencia = m15._ler_json(CONFERENCIA, "conferir")
    leitura = m15._ler_json(SOCIOS, "socios")
    manifesto = m15._ler_json(m15.MANIFESTO, "baixar da medição 15")
    lidos = ler_registros()
    fornecedores = agrupar_fornecedores(lidos["registros"])
    basicos = sorted(interesse(fornecedores))
    if basicos != conferencia["interesse"] or basicos != leitura["interesse"]:
        raise MedicaoInterrompida("Os fornecedores mudaram entre os passos: rode 'conferir' e 'socios' de novo")
    repetidos = frozenset(conferencia["basicos_repetidos_em_empresas"])
    medido, classe_de = medir(lidos, fornecedores, conferencia["natureza"], conferencia["opcao_mei"],
                              leitura["contagem"], repetidos)
    cadastro = classes_do_cadastro(fornecedores, conferencia["natureza"], conferencia["opcao_mei"],
                                   leitura["contagem"], repetidos)
    com_cnpj = Counter(classe_de[d] for d, dados in fornecedores.items() if dados["forma"] in FORMAS_DE_CNPJ)
    if _ordenado(com_cnpj) != cadastro["por_classe"]:
        raise MedicaoInterrompida("As classes dos fornecedores com CNPJ discordam da tabela da medição 15")
    descricao = {n["codigo"]: n["descricao"] for n in json.loads(M14.read_text(encoding="utf-8"))["naturezas_juridicas"]["tabela"]}
    cadastro["por_natureza"] = {codigo: {"descricao": descricao.get(codigo), **contagem}
                                for codigo, contagem in cadastro["por_natureza"].items()}

    m = lidos["medicao"]
    receita = m15.requisicoes_a_receita(m.coletor)
    # Mesma validação de `_ano`: o que não começa por um ano conta como sem data nas duas contagens.
    datas = sorted(str(r["dataCompra"]) for r in lidos["registros"].values() if _ano(r) != "sem data")
    conteudo = {
        "tipo": "contagem nos registros da pesquisa de preços que as medições 5 e 6 leram (só do cache), cruzados "
                "com os arquivos inteiros do CNPJ de 2026-11",
        "fontes": {
            "pesquisa_de_precos": "Compras.gov.br, modulo-pesquisa-preco/1_consultarMaterial, lida do cache local",
            "cadastro": "Receita Federal, dados abertos do CNPJ, pasta 2026-11 (Empresas, Simples, Naturezas em disco; "
                        "Socios lido em fluxo)",
        },
        "cadastro_do_cnpj": {
            "mes_de_referencia": m15.MES,
            "arquivos_baixados_em": [min(a["baixado_em"] for a in manifesto["arquivos"].values()),
                                               max(a["baixado_em"] for a in manifesto["arquivos"].values())],
            "socios_lidos_em": [min(a["lido_em"] for a in leitura["arquivos"]),
                                max(a["lido_em"] for a in leitura["arquivos"])],
        },
        "requisicoes": {
            "compras_gov_br_nesta_medicao": m.da_rede,
            "receita_nesta_medicao": leitura["requisicoes_a_receita"],
            "receita_usadas_do_teto_do_catalogo": receita,
        },
        "registros_lidos": {
            "linhas": lidos["linhas"],
            "registros_distintos_por_idItemCompra": len(lidos["registros"]),
            "itens_de_compra_com_mais_de_um_registro": lidos["itens_de_compra_com_mais_de_um_registro"],
            "data_da_compra": {"mais_antiga": datas[0][:10] if datas else None,
                               "mais_recente": datas[-1][:10] if datas else None,
                               "sem_data": len(lidos["registros"]) - len(datas)},
            "por_origem": lidos["por_origem"],
        },
        "tempo_e_memoria": {
            "conferir": {"segundos": conferencia["segundos"], "memoria": conferencia["memoria"]},
            "socios": {"segundos": leitura["segundos"], "memoria_antes": leitura["memoria_antes"],
                       "memoria_depois": leitura["memoria_depois"]},
            "conferido_contra_a_medicao_15": conferencia["conferido_contra_a_medicao_15"],
        },
        "regra": "privacidade.py com o cadastro de 2026-11 (decisões de 27 e 28/11/2026): qualquer sinal de uma "
                 "pessoa só mascara, e o fornecedor fica mascarado se qualquer registro dele ficar. Mascarar tira o "
                 "nome do fornecedor, não o preço",
        **medido,
        "cnpj_pelo_cadastro": cadastro,
        "ressalvas": [
            "O cadastro é o de 2026-11 e as compras vão de 2021 a 2026. Natureza, opção pelo MEI e quadro de sócios "
            "podem ter mudado entre a compra e o cadastro: uma empresa que era firma individual na época da compra "
            "pode aparecer hoje como limitada de dois sócios, e o contrário.",
            "Os registros não são uma amostra aleatória do acervo: são dois códigos inteiros, a primeira página "
            "(na ordem da API) de 30 códigos sorteados e de 10 materiais por PDM, e os 10 primeiros registros de 60 "
            "PDMs sorteados. As proporções valem para estes registros.",
            "Fora da base é CNPJ com dígito verificador certo cuja raiz não está no arquivo de Empresas de 2026-11. "
            "O projeto não baixou o arquivo de Estabelecimentos, que traz a situação cadastral; por isso não dá para "
            "dizer se o CNPJ foi baixado, aberto depois ou digitado errado.",
            "Identificador fora de CNPJ e CPF é mascarado como pessoa física pela regra atual, inclusive o marcador "
            "de fornecedor estrangeiro.",
            "O formato de firma individual na razão social é a regra da privacidade (raiz do CNPJ no começo ou 11 "
            "dígitos no fim): uma firma individual com outro formato não é pega por esse sinal.",
            "Os tempos dependem da máquina; a memória é a do processo inteiro de cada passo, incluída a leitura dos "
            "registros de preço do cache.",
        ],
    }
    conferir_sem_identificadores(json.dumps(conteudo, ensure_ascii=False), fornecedores)
    gravar("m16_fornecedores_da_pesquisa_de_precos", __doc__.splitlines()[0], m, conteudo)
    f = medido["fornecedores"]
    print(f"{f['distintos']} fornecedores: {f['visiveis']} visíveis, {f['mascarados']} mascarados; natureza fora da "
          f"tabela: {cadastro['natureza_fora_da_tabela']}; repetidos: {cadastro['repetidos_em_empresas_na_amostra']}.",
          file=sys.stderr)


PASSOS = {"conferir": conferir, "socios": socios, "resultado": resultado}


def main(argumentos=None) -> int:
    argumentos = list(sys.argv[1:] if argumentos is None else argumentos)
    if len(argumentos) != 1 or argumentos[0] not in PASSOS:
        print(f"Uso: python -m investigacao.m16_fornecedores_da_pesquisa_de_precos {{{'|'.join(PASSOS)}}}",
              file=sys.stderr)
        return 2
    try:
        PASSOS[argumentos[0]]()
    except (ErroDeColeta, ArquivoInvalido, CriterioDesconhecido) as erro:
        # As mensagens de erro dizem arquivo, linha e colunas, nunca o conteúdo.
        print(f"Parado: {type(erro).__name__}: {erro}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
