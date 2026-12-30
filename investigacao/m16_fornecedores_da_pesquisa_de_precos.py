"""Medição 16: fornecedores da pesquisa de preços cruzados com o cadastro do CNPJ de 2026-11.

Quatro passos, na ordem. Os dois primeiros não dependem um do outro e podem rodar ao mesmo tempo:

    python -m investigacao.m16_fornecedores_da_pesquisa_de_precos conferir   # sem rede: natureza e opção pelo MEI, nos arquivos em disco
    python -m investigacao.m16_fornecedores_da_pesquisa_de_precos socios     # rede: os 10 arquivos de sócios em fluxo, sem gravar
    python -m investigacao.m16_fornecedores_da_pesquisa_de_precos nomes      # sem rede: razão social do cadastro dos que a regra exibe
    python -m investigacao.m16_fornecedores_da_pesquisa_de_precos resultado  # sem rede: classes, motivos e efeito nos preços

Os registros de preço são os que as medições 5 e 6 leram da pesquisa de preços, relidos só do
cache: os dois códigos da prova inteiros, a primeira página dos códigos sorteados e dos materiais
por PDM (medição 5) e os 10 primeiros registros dos PDMs sorteados (medição 6). A chave do
registro é `idItemCompra`: `idCompraItem` se repete quando o mesmo item da compra tem mais de um
fornecedor. Os arquivos do CNPJ são os de 2026-11, baixados e conferidos pela medição 15.

A pesquisa de preços não informa natureza jurídica nem tipo de pessoa. Os sinais de uma pessoa só
são o cadastro (natureza, opção pelo MEI, quadro de sócios, CNPJ básico repetido) e o formato da
razão social, pela regra de `privacidade.py`.

O passo 'nomes' aplica a decisão de 28/11/2026 sobre o nome exibido: com mais de uma razão social
na compra, vale a do cadastro (`privacidade.nome_para_exibir`). A razão social do cadastro fica só
na memória do passo; o intermediário guarda marcas, não texto.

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
from investigacao.cadastro_cnpj import (TETO_DE_REPETIDOS, ArquivoInvalido, Vistos, ler_empresas, ler_simples,
                                        razoes_sociais)
from investigacao.coleta import Coletor, ErroDeColeta, montar_url
from investigacao.comum import PASTA_RESULTADOS, PRECO_MATERIAL, Medicao, gravar
from investigacao.documento import cnpj_valido, normalizar_documento, tem_formato_de_cpf
from investigacao.m05_precos import (MAIOR_DESCONTO, NAO_CONFIRMADO, PRECO_UNITARIO, CriterioDesconhecido, baixar_precos,
                                     classe_do_criterio)
from investigacao.texto import sem_acentos

MedicaoInterrompida = m15.MedicaoInterrompida
CONFERENCIA = m15.PASTA_DO_MES / "precos_conferencia.json"
SOCIOS = m15.PASTA_DO_MES / "precos_socios.json"
NOMES = m15.PASTA_DO_MES / "precos_nomes.json"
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
MARCADORES = {p.MARCADOR_DE_ESTRANGEIRO: "a palavra ESTRANGEIRO no lugar do documento"}

# Grupo do motivo do mascaramento, do ponto de vista de quem lê o resultado.
VISIVEL = "visível"
PELO_CADASTRO = "cadastro"
PELA_RAZAO_SOCIAL = "razão social (o cadastro exibiria)"
PELA_RAZAO_SOCIAL_DO_CADASTRO = "razão social do cadastro no formato de firma individual"
SEM_RAZAO_SOCIAL_NA_COMPRA = "sem razão social na compra"
FORA_DA_BASE = "fora da base do CNPJ"
REPETIDO = "CNPJ básico repetido em Empresas"
GRUPO_DA_FORMA = {CPF: "CPF", MASCARADO_NA_FONTE: "mascarado na fonte", VAZIO: "identificador vazio"}
MARCADOR = "marcador de estrangeiro"
NAO_RECONHECIDO = "identificador não reconhecido"
GRUPOS = (VISIVEL, PELO_CADASTRO, PELA_RAZAO_SOCIAL, PELA_RAZAO_SOCIAL_DO_CADASTRO, SEM_RAZAO_SOCIAL_NA_COMPRA,
          FORA_DA_BASE, REPETIDO, *GRUPO_DA_FORMA.values(), MARCADOR, NAO_RECONHECIDO)
# Palavras de ramo ou de forma de empresa, sem acento. Servem só para contar razões sociais sem
# nenhuma delas entre as que o cruzamento passou a exibir; não decidem nada.
PALAVRAS_DE_EMPRESA = frozenset("""
    AGRICOLA AGROINDUSTRIAL AGROPECUARIA ALIMENTACAO ALIMENTOS ATACADISTA ATACADO AUTOPECAS CASA CENTRO
    CLINICA COM COMBUSTIVEIS COMERCIAIS COMERCIAL COMERCIO CONFECCOES CONSTRUCAO CONSTRUCOES CONSTRUTORA
    DISTRIBUICAO DISTRIBUIDOR DISTRIBUIDORA DROGARIA EDITORA EDUCACAO ELETRICA ELETRONICA EMPREENDIMENTOS
    EMPRESA ENGENHARIA EPP EQUIPAMENTOS ESCOLA EXPORTACAO EXPORTADORA FARMACIA FERRAGENS FRIGORIFICO GRAFICA
    GRUPO HOLDING HOSPITALAR HOSPITALARES IMPORTACAO IMPORTADORA IND INDUSTRIA INDUSTRIAL INDUSTRIAS
    INFORMATICA LABORATORIO LATICINIOS LIVRARIA LOJA LOJAS MADEIREIRA MATERIAIS MATERIAL ME MEDICAMENTOS
    MERCADO MERCEARIA MOVEIS PADARIA PANIFICADORA PAPELARIA PECAS POSTO PRODUTOS QUIMICA REPRESENTACAO
    REPRESENTACOES SAUDE SERVICO SERVICOS SISTEMAS SOLUCOES SUPERMERCADO SUPERMERCADOS TECNOLOGIA
    TRANSPORTE TRANSPORTES UNIFORMES VAREJO VAREJISTA
""".split())
CRITERIOS = (PRECO_UNITARIO, MAIOR_DESCONTO, NAO_CONFIRMADO)
_ANO = re.compile(r"[0-9]{4}")
# Razão social curta demais colide com palavras comuns do resultado; documento curto, com números.
TAMANHO_MINIMO_PARA_VARRER = 8


def _sem_rede(*args, **kwargs):
    raise MedicaoInterrompida("Os registros da pesquisa de preços precisam estar no cache; esta leitura não usa a rede")


class MedicaoAnotada(Medicao):
    """Medicao que guarda as URLs pedidas, para achar no cache as respostas que nenhuma consulta lê."""

    def __init__(self, coletor: Coletor):
        super().__init__(coletor)
        self.urls: set[str] = set()

    def obter(self, base: str, parametros: dict | None = None, **pedido):
        self.urls.add(montar_url(base, parametros))
        return super().obter(base, parametros, **pedido)


def medicao_sem_rede() -> MedicaoAnotada:
    return MedicaoAnotada(Coletor(transporte=_sem_rede, transporte_em_fluxo=_sem_rede))


def respostas_fora_das_medicoes(m: Medicao) -> dict | None:
    """Respostas da pesquisa de preços guardadas no cache que nenhuma consulta desta medição lê.

    Elas não entram em medição nenhuma; a contagem existe para a procedência delas ficar registrada.
    None quando a medição não anotou as URLs.
    """
    usadas = getattr(m, "urls", None)
    if usadas is None:
        return None
    pasta = m.coletor.pasta / m.coletor.dominio_de(PRECO_MATERIAL)
    status, linhas = Counter(), 0
    for meta in sorted(pasta.glob("*.meta.json")):
        dados = json.loads(meta.read_text(encoding="utf-8"))
        url = dados.get("url") or ""
        if not url.startswith(PRECO_MATERIAL) or url in usadas:
            continue
        status[str(dados.get("status"))] += 1
        if dados.get("status") == 200:
            corpo = meta.with_name(meta.name.removesuffix(".meta.json") + ".corpo")
            linhas += len(json.loads(corpo.read_bytes().decode("utf-8")).get("resultado") or [])
    return {"respostas_por_status": dict(sorted(status.items())), "linhas_nas_respostas_200": linhas}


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
    return {"registros": registros, "linhas": sum(linhas.values()), "chaves_por_origem": dict(chaves),
            "itens_de_compra_com_mais_de_um_registro": sum(1 for n in itens.values() if n > 1),
            "por_origem": {origem: {"codigos_ou_pdms": consultas[origem], "linhas": linhas[origem],
                                    "registros_distintos": len(chaves[origem])} for origem in consultas}}


def ler_lotes(m: Medicao) -> list[tuple[str, list[dict]]]:
    """As consultas das medições 5 e 6, cada uma com a origem e os registros da resposta."""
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
    return lotes


def ler_registros(m: Medicao | None = None) -> dict:
    """Registros que as medições 5 e 6 leram da pesquisa de preços, pelas listas dos resultados versionados.

    Sem `m`, lê só do cache: registro que falta no cache para a medição em vez de ir à rede.
    """
    m = m or medicao_sem_rede()
    lidos = juntar_registros(ler_lotes(m))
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


def _mascarado_sem_nome_na_compra(marca: dict) -> bool:
    """True quando o fornecedor ficou sem nome só porque a compra veio vazia, sem sinal no cadastro."""
    return bool(marca["mascarado"]) and bool(marca.get("sem_nome_na_compra")) and not bool(marca.get("sinal_no_cadastro"))


def classe_do_fornecedor(dados: dict, natureza: dict, opcao_mei: dict, socios: dict, repetidos,
                         nomes_do_cadastro: dict | None = None) -> dict:
    """Classe, grupo do motivo e motivo de um fornecedor, pelas regras de 28/11/2026.

    Com CNPJ válido, vale `m15._classe_final`: o cadastro e a razão social de cada registro, e o
    fornecedor fica mascarado se qualquer registro dele ficar. Sem CNPJ válido, vale
    `privacidade.classificar_fornecedor` sem cadastro, e nada é exibido.

    `nomes_do_cadastro` é o que o passo 'nomes' anotou, por CNPJ, para cada fornecedor exibido: se
    `privacidade.nome_para_exibir` o mascara, ele fica mascarado como empresário individual quando a
    razão social do cadastro tem sinal de uma pessoa só, ou como sem confirmação de pessoa jurídica
    quando todos os registros da compra vieram sem razão social. Sem ele, a regra do nome não é
    aplicada, e `classe_antes_do_nome` é igual a `classe`.
    """
    documento = dados["documento"]
    if dados["forma"] not in FORMAS_DE_CNPJ:
        classe = _mais_mascarada({p.classificar_fornecedor(documento, nome) for nome in dados["nomes"]})
        if classe == p.PESSOA_JURIDICA:
            raise MedicaoInterrompida("Fornecedor sem CNPJ válido classificado como pessoa jurídica")
        grupo = GRUPO_DA_FORMA.get(dados["forma"]) or (MARCADOR if documento in MARCADORES else NAO_RECONHECIDO)
        return {"classe": classe, "classe_antes_do_nome": classe, "grupo": grupo, "motivo": grupo,
                "so_cadastro": None, "pela_razao_social": None, "natureza": None, "quadro": None}
    cadastro = _cadastro(documento[:8], natureza, opcao_mei, socios, repetidos)
    classe, motivo, so_cadastro, _ = m15._classe_final(documento, cadastro, {(None, nome) for nome in dados["nomes"]})
    antes_do_nome = classe
    if classe == p.PESSOA_JURIDICA and nomes_do_cadastro is not None:
        if documento not in nomes_do_cadastro:
            raise MedicaoInterrompida("Fornecedor exibido sem marca do passo 'nomes'")
        marca = nomes_do_cadastro[documento]
        if marca["mascarado"]:
            if _mascarado_sem_nome_na_compra(marca):
                classe, motivo = p.SEM_CONFIRMACAO, "o cadastro exibiria; sem razão social nos registros da compra"
            else:
                classe, motivo = p.MEI, "o cadastro exibiria; razão social do cadastro no formato de firma individual"
    if classe == p.PESSOA_JURIDICA:
        grupo = VISIVEL
    elif antes_do_nome == p.PESSOA_JURIDICA:
        grupo = SEM_RAZAO_SOCIAL_NA_COMPRA if classe == p.SEM_CONFIRMACAO else PELA_RAZAO_SOCIAL_DO_CADASTRO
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
    quadro = cadastro.socios
    return {"classe": classe, "classe_antes_do_nome": antes_do_nome, "grupo": grupo, "motivo": motivo,
            "so_cadastro": so_cadastro, "pela_razao_social": pela_razao_social,
            "natureza": "repetido em Empresas" if cadastro.repetido else (cadastro.natureza or "fora da base"),
            "quadro": "sem quadro" if quadro is None else f"{min(quadro[0], 3)}{'+' if quadro[0] >= 3 else ''} "
                                                         f"sócio(s), tipo {quadro[1]}"}


def tem_palavra_de_empresa(nomes) -> bool:
    """Alguma das razões sociais traz uma palavra de PALAVRAS_DE_EMPRESA (sem acento, por palavra inteira)."""
    return any(PALAVRAS_DE_EMPRESA & set(_nome_comparavel(nome).split()) for nome in nomes)


# ---------- medição ----------

def _ordenado(contagem: Counter) -> dict:
    return dict(sorted(contagem.items(), key=lambda par: (-par[1], str(par[0]))))


def _ano(registro: dict) -> str:
    ano = str(registro.get("dataCompra") or "")[:4]
    return ano if _ANO.fullmatch(ano) else "sem data"


def _parcela(parte: int, total: int) -> float | None:
    return round(parte / total, 4) if total else None


SEM_CONFIRMACAO_PARA_VISIVEL = f"{p.SEM_CONFIRMACAO} -> {p.PESSOA_JURIDICA}"
VISIVEL_PARA_VISIVEL = f"{p.PESSOA_JURIDICA} -> {p.PESSOA_JURIDICA}"


def medir(lidos: dict, fornecedores: dict, natureza: dict, opcao_mei: dict, socios: dict,
          repetidos=frozenset(), nomes_do_cadastro: dict | None = None) -> tuple[dict, dict]:
    """Formato do identificador, classes, motivos e efeito nos registros de preço, só em contagens.

    Devolve o resultado agregado e, à parte, a classe de cada fornecedor antes da regra do nome,
    pela chave de `agrupar_fornecedores`, que serve só para conferência e nunca vai para o
    resultado. Onde o identificador não aponta um fornecedor só, cada registro conta como um
    fornecedor. Sem `nomes_do_cadastro`, a regra do nome exibido não entra.
    """
    registros = lidos["registros"]
    formas = {forma: {"fornecedores": 0, "registros": 0} for forma in FORMAS}
    sem_identificador_unico = Counter()
    outros, classes, grupos, motivos = Counter(), Counter(), Counter(), Counter()
    registros_por_grupo, registros_por_motivo = Counter(), Counter()
    transicoes, registros_por_transicao = Counter(), Counter()
    liberados = {"natureza": Counter(), "quadro_de_socios": Counter(), "razao_social": Counter()}
    palavra_nos_visiveis = Counter()
    sinal = Counter()
    nomes = Counter()
    regra_do_nome = Counter()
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
        r = classe_do_fornecedor(dados, natureza, opcao_mei, socios, repetidos, nomes_do_cadastro)
        classe_de[chave_do_fornecedor] = r["classe_antes_do_nome"]
        classes[r["classe"]] += 1
        grupos[r["grupo"]] += 1
        registros_por_grupo[r["grupo"]] += quantos
        motivos[(r["classe"], r["grupo"], r["motivo"])] += 1
        registros_por_motivo[(r["classe"], r["grupo"], r["motivo"])] += quantos
        if dados["forma"] in FORMAS_DE_CNPJ:
            transicao = f"{r['pela_razao_social']} -> {r['classe']}"
            transicoes[transicao] += 1
            registros_por_transicao[transicao] += quantos
            if transicao == SEM_CONFIRMACAO_PARA_VISIVEL:
                # A regra só pela razão social não exibia; com o cadastro, aparecem com nome.
                liberados["natureza"][r["natureza"]] += 1
                liberados["quadro_de_socios"][r["quadro"]] += 1
                liberados["razao_social"]["com palavra de ramo ou de empresa" if tem_palavra_de_empresa(dados["nomes"])
                                          else "sem palavra de ramo ou de empresa"] += 1
            elif transicao == VISIVEL_PARA_VISIVEL:
                palavra_nos_visiveis["com palavra de ramo ou de empresa" if tem_palavra_de_empresa(dados["nomes"])
                                     else "sem palavra de ramo ou de empresa"] += 1
            if r["classe_antes_do_nome"] == p.PESSOA_JURIDICA and nomes_do_cadastro is not None:
                marca = nomes_do_cadastro[dados["documento"]]
                if marca["mascarado"]:
                    if _mascarado_sem_nome_na_compra(marca):
                        regra_do_nome["exibidos_sem_razao_social_na_compra"] += 1
                    else:
                        regra_do_nome["exibidos_mascarados_pela_razao_social_do_cadastro"] += 1
            com_sinal = {nome: p.sinal_de_uma_pessoa(nome=nome) is not None for nome in dados["nomes"]}
            if len(set(com_sinal.values())) > 1 and r["classe"] == p.PESSOA_JURIDICA:
                raise MedicaoInterrompida("Fornecedor com sinal de uma pessoa só em uma razão social ficou visível")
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
                # Visível com mais de uma razão social: o site tem de escolher qual nome mostrar.
                nomes["visiveis_antes_da_regra_do_nome"] += r["classe_antes_do_nome"] == p.PESSOA_JURIDICA
                if r["classe_antes_do_nome"] == p.PESSOA_JURIDICA and nomes_do_cadastro is not None:
                    marca = nomes_do_cadastro[dados["documento"]]
                    regra_do_nome["mascarados_pela_razao_social_do_cadastro"] += (
                        marca["mascarado"] and not _mascarado_sem_nome_na_compra(marca))
                    regra_do_nome["nome_do_cadastro"] += not marca["mascarado"] and not marca["ressalva"]
                    regra_do_nome["nome_da_compra_mais_recente_por_falta_no_cadastro"] += (
                        not marca["mascarado"] and marca["ressalva"])
                    regra_do_nome["nome_do_cadastro_igual_a_um_da_compra"] += marca["igual_a_um_da_compra"]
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
                chave: nomes[chave] for chave in ("fornecedores", "registros", "visiveis_antes_da_regra_do_nome",
                                                  "depois_de_tirar_acento_pontuacao_e_caixa",
                                                  "com_sinal_em_uma_razao_social_e_nao_em_outra",
                                                  "maximo_de_razoes_sociais_por_fornecedor")},
            "classe_so_pela_razao_social_contra_classe_com_o_cadastro": {
                transicao: {"fornecedores": n, "registros": registros_por_transicao[transicao]}
                for transicao, n in _ordenado(transicoes).items()},
            "liberados_pelo_cadastro": {
                "o_que_sao": "fornecedores que a regra só pela razão social deixava sem confirmação e que o cadastro "
                             "exibe; a razão social não tem marca de sociedade",
                "fornecedores": transicoes[SEM_CONFIRMACAO_PARA_VISIVEL],
                "por_natureza": _ordenado(liberados["natureza"]),
                "por_quadro_de_socios": _ordenado(liberados["quadro_de_socios"]),
                "por_razao_social": _ordenado(liberados["razao_social"]),
                "visiveis_pelas_duas_regras_por_razao_social": _ordenado(palavra_nos_visiveis),
                "limite": "a palavra de ramo ou de empresa é uma lista fixa (PALAVRAS_DE_EMPRESA); sem ela, a razão "
                          "social pode ou não ser nome de pessoa, e só lendo dá para saber",
            },
        },
        "nome_exibido": {
            "regra": "decisão de 28/11/2026: com mais de uma razão social na compra, vale a do cadastro de 2026-11; "
                     "sem ela, a da compra mais recente, com ressalva; sinal de uma pessoa só em qualquer variante, "
                     "inclusive a do cadastro, mascara, mesmo com uma razão social só na compra "
                     "(privacidade.nome_para_exibir)",
            "aplicada": nomes_do_cadastro is not None,
            "exibidos_mascarados_pela_razao_social_do_cadastro": regra_do_nome[
                "exibidos_mascarados_pela_razao_social_do_cadastro"],
            "exibidos_sem_razao_social_na_compra": regra_do_nome[
                "exibidos_sem_razao_social_na_compra"],
            "com_mais_de_uma_razao_social": {
                "visiveis_antes_da_regra_do_nome": nomes["visiveis_antes_da_regra_do_nome"],
                **{chave: regra_do_nome[chave] for chave in (
                    "nome_do_cadastro", "nome_da_compra_mais_recente_por_falta_no_cadastro",
                    "mascarados_pela_razao_social_do_cadastro", "nome_do_cadastro_igual_a_um_da_compra")}},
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


def _textos_do_json(valor):
    """As chaves e os valores de um JSON já lido, em texto e sem o escape."""
    if isinstance(valor, dict):
        for chave, dentro in valor.items():
            yield chave
            yield from _textos_do_json(dentro)
    elif isinstance(valor, list):
        for dentro in valor:
            yield from _textos_do_json(dentro)
    elif isinstance(valor, str):
        yield valor


def conferir_sem_identificadores(texto: str, fornecedores: dict) -> None:
    """Para se o texto trouxer o documento, a raiz do CNPJ ou a razão social de algum fornecedor.

    O documento é procurado sem pontuação e com a de costume (`formas_escritas`); a razão social,
    sem diferenciar maiúsculas. Pedaços com menos de TAMANHO_MINIMO_PARA_VARRER caracteres e os
    marcadores fixos da fonte ficam de fora. A mensagem não diz qual pedaço apareceu.

    A busca vale para o texto como está, que cobre os números, e, se ele for um JSON, para cada chave
    e valor já lidos: no texto, aspas, barra invertida e acento podem estar com escape, e a razão
    social com um deles não seria achada.
    """
    try:
        lidos = _textos_do_json(json.loads(texto))
    except ValueError:  # não é JSON: não há escape para desfazer
        lidos = ()
    maiusculo = "\n".join((texto, *lidos)).upper()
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


def _carregar() -> tuple[dict, dict, dict, dict, dict, frozenset]:
    """Os intermediários de 'conferir' e 'socios', os registros e os fornecedores, conferidos entre si."""
    conferencia = m15._ler_json(CONFERENCIA, "conferir")
    leitura = m15._ler_json(SOCIOS, "socios")
    manifesto = m15._ler_json(m15.MANIFESTO, "baixar da medição 15")
    lidos = ler_registros()
    fornecedores = agrupar_fornecedores(lidos["registros"])
    basicos = sorted(interesse(fornecedores))
    if basicos != conferencia["interesse"] or basicos != leitura["interesse"]:
        raise MedicaoInterrompida("Os fornecedores mudaram entre os passos: rode 'conferir' e 'socios' de novo")
    return conferencia, leitura, manifesto, lidos, fornecedores, frozenset(conferencia["basicos_repetidos_em_empresas"])


def _visiveis(classe_de: dict, fornecedores: dict) -> dict:
    return {chave: dados for chave, dados in fornecedores.items() if classe_de[chave] == p.PESSOA_JURIDICA}


def marcar_nomes(visiveis: dict, registros: dict, do_cadastro: dict) -> dict:
    """Por CNPJ exibido, o que a regra do nome faz, sem o texto.

    `do_cadastro` traz a razão social do cadastro por CNPJ básico. Cada marca diz se o fornecedor
    fica mascarado (`privacidade.nome_para_exibir` devolve None, com uma ou mais razões sociais na
    compra), se a razão social do cadastro tem o sinal de uma pessoa só, se todos os registros da
    compra vieram sem razão social, se o nome exibido é o da compra mais recente por falta no
    cadastro e se a razão social do cadastro é igual a uma das da compra sem acento, pontuação e
    caixa.
    """
    marcas = {}
    for dados in visiveis.values():
        documento = dados["documento"]
        no_cadastro = do_cadastro.get(documento[:8])
        pares = [(registros[chave].get("dataCompra"), registros[chave].get("nomeFornecedor"))
                 for chave in dados["registros"]]
        escolhido, ressalva = p.nome_para_exibir(pares, no_cadastro)
        sinal_no_cadastro = p.sinal_de_uma_pessoa(nome=no_cadastro) is not None
        sem_nome = not any(dados["nomes"])
        marcas[documento] = {
            "mascarado": escolhido is None, "sinal_no_cadastro": sinal_no_cadastro,
            "sem_nome_na_compra": sem_nome, "ressalva": ressalva is not None,
            "igual_a_um_da_compra": bool(no_cadastro) and _nome_comparavel(no_cadastro) in {
                _nome_comparavel(nome) for nome in dados["nomes"] if nome}}
    return marcas


def nomes() -> None:
    """Razão social do cadastro dos fornecedores que a regra exibe, para a regra do nome exibido.

    Sem rede: relê Empresas em disco, conferindo o SHA-256 de cada arquivo. A razão social fica
    só na memória; o intermediário guarda os CNPJs básicos lidos, as marcas de `marcar_nomes` e
    contagens sobre todos os exibidos.
    """
    conferencia, leitura, manifesto, lidos, fornecedores, repetidos = _carregar()
    _, classe_de = medir(lidos, fornecedores, conferencia["natureza"], conferencia["opcao_mei"], leitura["contagem"],
                         repetidos)
    visiveis = _visiveis(classe_de, fornecedores)
    basicos = frozenset(dados["documento"][:8] for dados in visiveis.values())
    inicio = time.perf_counter()
    do_cadastro: dict[str, str] = {}
    for registro in m15._arquivos_do_grupo(manifesto, "Empresas"):
        parte = m15.ler_conferido(m15._caminho_do_registro(registro), registro["sha256"],
                                  lambda blocos: razoes_sociais(blocos, basicos, nome=registro["nome"]))
        if set(parte) & set(do_cadastro):
            raise MedicaoInterrompida("Um CNPJ básico pedido aparece em dois arquivos de Empresas")
        do_cadastro.update(parte)
    marcas = marcar_nomes(visiveis, lidos["registros"], do_cadastro)
    todos = {"sem_razao_social_no_cadastro": sum(1 for b in basicos if not do_cadastro.get(b)),
             "com_sinal_na_razao_social_do_cadastro": sum(1 for b in basicos
                                                          if p.sinal_de_uma_pessoa(nome=do_cadastro.get(b)) is not None)}
    do_cadastro = None
    m15._gravar_json(NOMES, {"mes": m15.MES, "feito_em": m15._agora(), "segundos": round(time.perf_counter() - inicio, 1),
                             "memoria": m15.memoria(), "interesse": sorted(basicos), "marcas": marcas,
                             "todos_os_exibidos": todos})
    print(f"{len(basicos)} CNPJs básicos e {len(marcas)} CNPJs exibidos; "
          f"{sum(m['mascarado'] for m in marcas.values())} mascarados pela regra do nome; todos os exibidos: {todos}; "
          f"{round(time.perf_counter() - inicio, 1)} s.", file=sys.stderr)


def resultado() -> None:
    conferencia, leitura, manifesto, lidos, fornecedores, repetidos = _carregar()
    leitura_de_nomes = m15._ler_json(NOMES, "nomes")
    _, antes = medir(lidos, fornecedores, conferencia["natureza"], conferencia["opcao_mei"], leitura["contagem"],
                     repetidos)
    visiveis = _visiveis(antes, fornecedores)
    if sorted({dados["documento"][:8] for dados in visiveis.values()}) != leitura_de_nomes["interesse"]:
        raise MedicaoInterrompida("Os fornecedores exibidos mudaram depois do passo 'nomes': rode 'nomes' de novo")
    medido, classe_de = medir(lidos, fornecedores, conferencia["natureza"], conferencia["opcao_mei"],
                              leitura["contagem"], repetidos, nomes_do_cadastro=leitura_de_nomes["marcas"])
    medido["nome_exibido"]["todos_os_exibidos_antes_da_regra_do_nome"] = {
        "cnpjs_basicos": len(leitura_de_nomes["interesse"]), **leitura_de_nomes["todos_os_exibidos"]}
    cadastro = classes_do_cadastro(fornecedores, conferencia["natureza"], conferencia["opcao_mei"],
                                   leitura["contagem"], repetidos)
    com_cnpj = Counter(classe_de[d] for d, dados in fornecedores.items() if dados["forma"] in FORMAS_DE_CNPJ)
    if _ordenado(com_cnpj) != cadastro["por_classe"]:
        raise MedicaoInterrompida("As classes dos fornecedores com CNPJ discordam da tabela da medição 15")
    descricao = {n["codigo"]: n["descricao"] for n in json.loads(M14.read_text(encoding="utf-8"))["naturezas_juridicas"]["tabela"]}
    cadastro["por_natureza"] = {codigo: {"descricao": descricao.get(codigo), **contagem}
                                for codigo, contagem in cadastro["por_natureza"].items()}
    cadastro = {"o_que_e": "as contagens da medição 15 para os fornecedores com CNPJ, antes da regra do nome exibido",
                **cadastro}
    # A medição 11 junta os registros das mesmas consultas da medição 5 pela chave idCompraItem.
    da_m05 = set().union(*(chaves for origem, chaves in lidos["chaves_por_origem"].items()
                           if origem.startswith("medição 5")))
    itens_da_m05 = {lidos["registros"][chave].get("idCompraItem") for chave in da_m05}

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
            "respostas_no_cache_que_nenhuma_medicao_le": respostas_fora_das_medicoes(m),
            "chave_idCompraItem_na_medicao_11": {
                "o_que_e": "a medição 11 lê as consultas da medição 5 e junta os registros por idCompraItem; a chave "
                           "do registro é idItemCompra",
                "registros_pela_chave_idItemCompra": len(da_m05),
                "registros_que_sobram_pela_chave_idCompraItem": len(itens_da_m05),
                "registros_que_a_medicao_11_deixa_de_fora": len(da_m05) - len(itens_da_m05),
            },
        },
        "tempo_e_memoria": {
            "conferir": {"segundos": conferencia["segundos"], "memoria": conferencia["memoria"]},
            "socios": {"segundos": leitura["segundos"], "memoria_antes": leitura["memoria_antes"],
                       "memoria_depois": leitura["memoria_depois"]},
            "nomes": {"segundos": leitura_de_nomes["segundos"], "memoria": leitura_de_nomes["memoria"]},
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
            "Pela decisão de 28/11/2026, a palavra ESTRANGEIRO no lugar do documento é fornecedor estrangeiro, e "
            "qualquer outro identificador fora de CNPJ e CPF é identificador não reconhecido; os dois saem sem nome. "
            "A pesquisa de preços não informa tipo de pessoa, então um estrangeiro com outro identificador fica como "
            "não reconhecido.",
            "A razão social do cadastro, usada no nome exibido, é a de 2026-11, não a da data da compra.",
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


PASSOS = {"conferir": conferir, "socios": socios, "nomes": nomes, "resultado": resultado}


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
