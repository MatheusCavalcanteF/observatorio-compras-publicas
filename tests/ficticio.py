"""Carga fictícia para os testes do pacote `observatorio`: registros, cadastro e o que nunca pode sair.

Os nomes e documentos daqui foram inventados. Os CNPJs têm dígito verificador certo porque a regra confere.
"""
import json
import tempfile
from pathlib import Path

from investigacao.documento import digitos_verificadores_cnpj
from observatorio.exportar import Carga, Tratados, gravar_dados
from observatorio.fornecedores import CadastroDoMes

ATAQUE = '<script>alert("x")</script>'
ATAQUE_EM_ATRIBUTO = '"><img src=x onerror=alert(1)>'
FORMULA = '=HYPERLINK("http://exemplo.com";"abra")'


def texto_do_arquivo(caminho: Path) -> str:
    """O arquivo do site como texto. Da imagem, os bytes um a um: quem procura um segredo procura nela também."""
    return caminho.read_bytes().decode("latin-1") if caminho.suffix == ".png" else caminho.read_text(encoding="utf-8")


def ficha(tratados: Tratados, tipo: str, codigo: str) -> dict:
    """De onde sai a página de um órgão ou de um fornecedor. A geração apaga as fichas no fim, e aqui elas são gravadas de novo."""
    with tempfile.TemporaryDirectory() as pasta:
        gravar_dados(tratados, Path(pasta) / "site", Path(pasta) / "fichas")
        return json.loads((Path(pasta) / "fichas" / tipo / f"{codigo}.json").read_text(encoding="utf-8"))


def cnpj(base12: str) -> str:
    return base12 + digitos_verificadores_cnpj(base12)


# Exibidos
INDUSTRIA = cnpj("223334440001")      # sociedade anônima, escrita de dois jeitos na compra
DISTRIBUIDORA = cnpj("334445550001")  # limitada de dois sócios
HOSTIL = cnpj("778889990001")         # sociedade anônima com marcação no lugar do nome
# Mascarados
MEI = cnpj("667778880001")
SLU = cnpj("112223330001")            # limitada de um sócio só, pessoa física
MATRIZ = cnpj("889990000001")         # a filial traz razão social de firma individual, e a matriz não
FILIAL = cnpj("889990000002")
AUSENTE = cnpj("445556660001")        # não está no cadastro
CPF = "00011122233"
PASSAPORTE = "EX987654321"            # com tipoPessoa PE
ILEGIVEL = "987654321"                # tamanho que não é de CPF nem de CNPJ

NOMES_SECRETOS = {
    "pf": "FULANA SECRETA DE EXEMPLO", "mei": "BELTRANO OCULTO DE EXEMPLO", "slu": "CICRANA RESERVADA MATERIAIS LTDA",
    "matriz": "ARMAZEM ENCOBERTO LTDA", "filial": "DELTRANA VELADA DE EXEMPLO", "ausente": "FORNECEDORA INCERTA LTDA",
    "estrangeiro": "MARY OBSCURED EXAMPLE", "outro_estrangeiro": "JOHN CONCEALED EXAMPLE", "pe": "ANNE UNSEEN EXAMPLE",
    "ilegivel": "HOMERA ENIGMA DE EXEMPLO", "sem_documento": "IRACEMA DISCRETA DE EXEMPLO",
    "socio": "SOCIO INVISIVEL DE EXEMPLO"}
# Palavras que só existem nos nomes acima: uma que apareça em qualquer arquivo já é vazamento.
PALAVRAS_SECRETAS = ("SECRETA", "OCULTO", "RESERVADA", "ENCOBERTO", "VELADA", "INCERTA", "OBSCURED", "CONCEALED", "UNSEEN",
                     "ENIGMA", "DISCRETA", "INVISIVEL")
DOCUMENTOS_SECRETOS = (MEI, SLU, MATRIZ, FILIAL, AUSENTE, CPF, PASSAPORTE, ILEGIVEL)

NATUREZA = {"22333444": "2054", "33444555": "2062", "77888999": "2054", "66777888": "2135", "11222333": "2062",
            "88999000": "2062"}
OPCAO_MEI = {"66777888": "S", "11222333": "N"}
SOCIOS = {"33444555": [2, "2"], "11222333": [1, "2"], "88999000": [2, "2"]}
RAZOES_SOCIAIS = {"22333444": "INDUSTRIA EXEMPLO S.A.", "33444555": "DISTRIBUIDORA MODELO LTDA",
                  "77888999": f"FABRICA {ATAQUE} S.A.", "88999000": NOMES_SECRETOS["matriz"]}


def razoes(por_basico: dict[str, str]) -> dict[str, frozenset[str]]:
    """As razões sociais na forma em que o cadastro do mês as devolve: todas as de cada CNPJ básico."""
    return {basico: frozenset({nome}) for basico, nome in por_basico.items()}


class Cadastro:
    """Cadastro fictício que anota de quem a razão social foi pedida."""

    def __init__(self):
        self.pedidos: list[frozenset[str]] = []

    def ler(self, basicos: frozenset[str]) -> dict[str, frozenset[str]]:
        self.pedidos.append(basicos)
        return razoes({basico: RAZOES_SOCIAIS[basico] for basico in basicos if basico in RAZOES_SOCIAIS})

    def do_mes(self) -> CadastroDoMes:
        return CadastroDoMes(mes="2026-11", natureza=NATUREZA, opcao_mei=OPCAO_MEI, socios=SOCIOS, ler_razoes_sociais=self.ler)


def cadastro() -> CadastroDoMes:
    return Cadastro().do_mes()


def registro(chave: int, **campos) -> dict:
    """Um registro da pesquisa de preços como a fonte o entrega. A UASG começa com zero, e `idCompra` o perde."""
    base = {
        "idItemCompra": chave, "idCompraItem": f"07001405900422025{chave:05d}", "idCompra": 7001405900422025,
        "codigoItemCatalogo": 100, "descricaoItem": "ITEM DE EXEMPLO", "codigoPdm": 500, "nomePdm": "MATERIAL DE EXEMPLO",
        "codigoClasse": 7510, "nomeClasse": "ARTIGOS DE EXEMPLO", "dataCompra": f"2026-{1 + chave % 6:02d}-15",
        "precoUnitario": 10.0 + chave % 5, "quantidade": 100.0, "siglaUnidadeFornecimento": "CX",
        "capacidadeUnidadeFornecimento": 50.0, "siglaUnidadeMedida": "UN", "estado": "PA", "codigoMunicipio": 1501402,
        "municipio": "BELÉM", "codigoUasg": "070014", "nomeUasg": "UNIDADE DE EXEMPLO", "codigoOrgao": 26000, "esfera": "F",
        "poder": "E", "marca": "MARCA EXEMPLO", "criterioJulgamento": "V", "percentualMaiorDesconto": 0.0,
        "niFornecedor": DISTRIBUIDORA, "nomeFornecedor": "DISTRIBUIDORA MODELO LTDA", "tipoPessoa": None,
        "dataHoraAtualizacaoItem": "2026-10-01T00:00:00"}
    return {**base, **campos}


def registros() -> list[dict]:
    """Dois materiais. No código 100, em caixa de 50 unidades: todas as classes, as duas marcas e texto hostil."""
    n = NOMES_SECRETOS
    linhas = [registro(chave) for chave in range(1, 31)]                                             # 30 da distribuidora
    linhas += [registro(chave, niFornecedor=INDUSTRIA, nomeFornecedor=nome)                           # 4 da indústria
               for chave, nome in ((31, "Industria Exemplo SA"), (32, "Industria Exemplo SA"),
                                   (33, "INDUSTRIA EXEMPLO S/A"), (34, "INDUSTRIA EXEMPLO S/A"))]
    linhas += [registro(35, niFornecedor=CPF, nomeFornecedor=n["pf"]), registro(36, niFornecedor=CPF, nomeFornecedor=n["pf"]),
               registro(37, niFornecedor=MEI, nomeFornecedor=f"66.777.888 {n['mei']}"),
               registro(38, niFornecedor=SLU, nomeFornecedor=n["slu"], marca="RESERVADA"),            # marca que entrega o nome
               registro(39, niFornecedor=MATRIZ, nomeFornecedor=n["matriz"]),
               registro(40, niFornecedor=FILIAL, nomeFornecedor=f"88.999.000 {n['filial']}"),
               registro(41, niFornecedor=AUSENTE, nomeFornecedor=n["ausente"], marca=f"CNPJ {AUSENTE}"),
               registro(42, niFornecedor="ESTRANGEIRO", nomeFornecedor=n["estrangeiro"]),
               registro(43, niFornecedor="ESTRANGEIRO", nomeFornecedor=n["outro_estrangeiro"]),
               registro(44, niFornecedor=PASSAPORTE, nomeFornecedor=n["pe"], tipoPessoa="PE"),
               registro(45, niFornecedor=ILEGIVEL, nomeFornecedor=n["ilegivel"]),
               registro(46, niFornecedor=None, nomeFornecedor=None), registro(47, niFornecedor="", nomeFornecedor=""),
               registro(48, niFornecedor=None, nomeFornecedor=n["sem_documento"], marca=n["sem_documento"].title())]
    linhas += [registro(49, niFornecedor=HOSTIL, nomeFornecedor=f"FABRICA {ATAQUE} S.A.", marca=FORMULA,
                        nomeUasg=f"ORGAO {ATAQUE_EM_ATRIBUTO}", municipio=ATAQUE)]
    linhas += [registro(50, precoUnitario=0.24, quantidade=5000.0, marca="+55 PECA"),                 # preço da peça
               registro(51, precoUnitario=1200.0, quantidade=1.0, marca="@LOTE"),                     # lote com quantidade 1
               registro(52, precoUnitario=9000.0, quantidade=3.0, marca="-1+1"),                      # só valor atípico
               registro(53, precoUnitario=0.0), registro(54, precoUnitario=None),
               registro(55, criterioJulgamento="D"), registro(56, criterioJulgamento="0"),
               registro(57, dataCompra=None, estado=None, municipio=None, codigoMunicipio=None, marca=None)]
    linhas += [registro(58, idCompraItem=registro(1)["idCompraItem"], niFornecedor=INDUSTRIA,         # mesmo item, outro fornecedor
                        nomeFornecedor="INDUSTRIA EXEMPLO S/A")]
    hostil = {"codigoItemCatalogo": 200, "descricaoItem": f"ITEM {ATAQUE}", "codigoPdm": 600, "nomePdm": f"MATERIAL {ATAQUE}",
              "codigoClasse": 8110, "nomeClasse": f"CLASSE {ATAQUE_EM_ATRIBUTO}", "siglaUnidadeFornecimento": f"UN{ATAQUE}",  # sem espaço, como toda sigla da fonte
              "capacidadeUnidadeFornecimento": 0.0, "siglaUnidadeMedida": None, "dataCompra": "2025-07-01"}
    linhas += [registro(chave, **hostil) for chave in range(101, 104)]
    return linhas


def carga() -> Carga:
    """Os registros em duas consultas que se cruzam, como código e PDM fazem na coleta."""
    linhas = registros()
    return Carga(lotes=[linhas[:40], linhas[30:]], coleta_inicio="2026-11-13T04:06:22Z", coleta_fim="2026-11-13T04:14:12Z",
                 totais_por_pdm={"500": 900}, totais_por_codigo={200: 3})
