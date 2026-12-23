# Observatório de Compras Públicas

Nome provisório. Projeto em construção: ainda não há site publicado.

A primeira versão vai mostrar preços de materiais com código de catálogo comprados pelo
Compras.gov.br, o sistema de compras do governo federal, que também atende parte dos estados
e municípios. Para cada item, ela vai responder a duas perguntas: esse preço faz sentido perto
do que outros órgãos pagaram, e quem forneceu.

Ela não vai cobrir as compras feitas em outros sistemas, que são a maior parte das
municipais, nem serviços. Essas ficam para fases seguintes, descritas em `docs/plano.md`.

## O que existe hoje

- `docs/plano.md`: o que as fontes entregam, a arquitetura, o escopo da primeira versão,
  os riscos e as fases.
- `observatorio/`: núcleo offline da primeira versão — contrato de dados e marcas
  (`precos.py`), cruzamento com o cadastro do CNPJ, mascaramento e lista de quem fornece
  (`fornecedores.py`), exportação em Parquet, JSON e CSV com conciliação, manifesto, varredura
  de dado pessoal e trava de tamanho (`exportar.py`), páginas estáticas (`site.py`), geração
  local a partir do cache ou de uma coleta (`gerar.py`) e coleta retomável, com os anexos de
  versão do acervo mascarado (`coletar.py`). A coleta ainda não rodou contra a fonte.
- `.github/workflows/ci.yml`: testes sem rede e auditoria das dependências.
- `investigacao/`: os scripts que geraram cada número do plano, com semente fixa, e os
  resultados em `investigacao/resultados/`.
- `tests/`: testes sem rede do cliente de coleta, do sorteio, do mascaramento de
  fornecedor (com cada código de natureza jurídica), da validação de CNPJ numérico e
  alfanumérico, do escape de texto, do resumo de preços, da página de prova, da leitura da
  listagem de arquivos do CNPJ, do download desses arquivos, da leitura em fluxo de empresas,
  Simples e sócios, da classificação dos fornecedores da pesquisa de preços e do pacote
  `observatorio/` de ponta a ponta, da coleta aos anexos de versão.

## O que a investigação encontrou

Medições de 13 a 28 de novembro de 2026, detalhadas no plano, e decisões até 27 de novembro:

- O Compras.gov.br tinha de 16% a 25% das contratações que o PNCP recebeu em três dias
  sorteados. Das contratações municipais de uma amostra de 1.959, 8% vieram dele.
- No módulo de contratações do Compras.gov.br, os itens incluídos depois de 17 de abril de
  2026 não trazem código de catálogo. Antes disso, 79% traziam (amostra de 18.477 itens).
- Para o milho verde em conserva comprado por quilograma, a mediana é R$ 16,82 e metade dos
  preços fica entre R$ 13,84 e R$ 20,26, em 1.580 registros com critério de julgamento
  confirmado como preço unitário. Nesse grupo, o menor preço é R$ 0,01 e o maior, R$ 166,67.
- O código do critério de julgamento na pesquisa de preços mistura dois sistemas, e o
  percentual de desconto não basta para separar o maior desconto. Só entra nas estatísticas o
  critério confirmado como preço unitário; um valor desconhecido interrompe a coleta.
- A fonte publica o CPF de fornecedores pessoa física. O projeto mascara pessoa física e
  empresário individual antes de gerar qualquer arquivo publicável. Fornecedor estrangeiro e
  identificador que não é CNPJ nem CPF também saem sem nome, cada um na sua classe.
- Os arquivos abertos do CNPJ, que dizem a natureza jurídica de cada empresa, estão num
  compartilhamento de arquivos da Receita, uma pasta por mês. Para ler a natureza
  jurídica e a opção pelo MEI bastam 1,71 GB dos 7,87 GB publicados em novembro de 2026.
- A tabela de naturezas jurídicas tem sete códigos de uma pessoa só, entre eles o empresário
  individual, e a sociedade limitada de um sócio não tem código próprio. Esses fornecedores
  ficam sem nome, como a pessoa física e o MEI.
  Para achar a limitada de um sócio, o arquivo de sócios é lido em fluxo e só o número e o
  tipo de sócio por CNPJ ficam, sem contar administrador e diretor; nome de sócio nunca é
  guardado.
- Os arquivos de novembro de 2026 foram baixados e conferidos pela forma de cada campo:
  71 milhões de linhas de empresas, 51 milhões do Simples e 29 milhões de sócios, todas no
  leiaute esperado e nenhuma com CNPJ alfanumérico. Dos 3.887 fornecedores de uma amostra de
  resultados, 1.405 (36%) ficam com nome visível; 1.996 são sociedades limitadas de um sócio
  só pessoa física. Basta um sinal de uma pessoa só para mascarar: o cadastro, a natureza
  informada na compra ou a razão social no formato de firma individual. Esses dois últimos
  sinais mascaram 8 fornecedores que o cadastro sozinho exibiria.
- Na pesquisa de preços, que é a fonte da primeira versão, 1.383 dos 5.037 fornecedores de
  15.005 registros ficam com nome visível. O preço continua aparecendo, mas 73% dos registros
  ficam com o fornecedor mascarado, a maioria por ser limitada de um sócio só. A razão social,
  único sinal que essa fonte dá além do cadastro, mascarou sozinha 5 fornecedores. Quando a
  compra traz mais de uma razão social para o mesmo CNPJ, o site mostra a do cadastro.

## Como rodar

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m observatorio.gerar --saida build/fase1
```

Para uma coleta nova, por classe, PDM ou código de item:

```
.venv/Scripts/python -m observatorio.coletar coletar --classe 7510
.venv/Scripts/python -m observatorio.gerar --coleta dados/coleta_fase1 --sem-cadastro
.venv/Scripts/python -m observatorio.coletar preparar-release --coleta dados/coleta_fase1 --sem-cadastro
.venv/Scripts/python -m observatorio.coletar verificar-release build/release
```

Só o primeiro comando usa a rede. Ele guarda cada página aceita em `dados/`, fora do Git, e
continua de onde parou quando roda de novo. Com `--sem-cadastro`, todos os fornecedores saem sem
nome. Por enquanto uma coleta nova precisa dessa opção: o cruzamento com o cadastro do CNPJ só
cobre os fornecedores da carga da investigação, e sem ele a geração para.

As medições estão descritas em `investigacao/README.md`.
