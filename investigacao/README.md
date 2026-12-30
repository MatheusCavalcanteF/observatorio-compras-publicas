# Investigação

Scripts de medição sobre as fontes de dados de compras públicas. Cada número citado
em `docs/plano.md` aponta para o script daqui que o gerou e para o tamanho da amostra.

## Revisão das embalagens dos materiais

Execute `python -m investigacao.revisao_embalagens baixar` para completar o cache das consultas das medições 5 e 6.
O passo `python -m investigacao.revisao_embalagens medir` usa apenas o cache e imprime os agregados das medições
17, 21 e 22 afetados pela regra de embalagem. Preserva os resultados históricos. A [comparação de 27/12](../docs/plano.md#revisão-das-embalagens-em-27122026)
usa a mesma coleta para as duas regras. Uma coleta de outra data pode ter preços e grupos diferentes.

## Regras desta pasta

- Todo sorteio usa semente fixa (`amostra.SEMENTE`), para que a medição possa ser repetida.
- As respostas brutas ficam em `dados/cache/`, fora do Git. Rodar de novo lê o cache
  e não consulta a fonte outra vez.
- Cada fonte tem um teto de requisições para a etapa inteira, intervalo de 1 segundo
  entre chamadas e parada na terceira resposta 429 ou 403 seguida. Os tetos estão em
  `fontes.json`: 1.500 para o Compras.gov.br, 800 para o PNCP, 60 para os arquivos do CNPJ da
  Receita (22 arquivos por mês), 10 para o servidor de arquivos da CGU (dois por dia), 5 para a
  consulta de veículos da FIPE (só sondagem), 5 ou 10 para os endereços do TCU, do Querido Diário e do
  manual do TCE-RS que entraram com a medição 23, 5 para o portal de dados abertos do SUS, 15 para o
  servidor de arquivos dele e 30 para cada outra fonte.
- A coleta só fala com os domínios listados em `fontes.json`, sempre por HTTPS. O servidor de arquivos do
  SUS é compartilhado com outros donos: nele só vale a pasta do BPS, no campo `caminho`.
- Na mesma fonte, um script por vez. Em fontes diferentes, podem rodar juntos.
- Os resultados em `resultados/` não trazem nome nem documento de fornecedor.
- Os arquivos do CNPJ baixados vão para `dados/cnpj/`, fora do Git. O de sócios não é gravado:
  é lido direto da resposta.

## Como rodar

```
python -m venv .venv
.venv/Scripts/python -m pip install -r requirements.txt
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -m investigacao.m01_datas_e_limites
.venv/Scripts/python -m investigacao.coleta --orcamento
```

Os testes não usam rede. As medições usam, na primeira vez. Várias leem o que as anteriores
gravaram, então rode na ordem dos números.

## Medições

| Script | O que mede | Tipo |
|---|---|---|
| `m01_datas_e_limites` | Data final inclusiva ou não, histórico mensal, atraso, paginação | Contagem |
| `m02_cadastro_orgaos` | Cadastro de unidades e órgãos, de onde vem a esfera | Contagem |
| `m03_amostra_itens` | Código de catálogo, resultado, unidades e dispersão em itens | Amostra |
| `m04_codigo_no_tempo` | Quando o código de catálogo some do módulo de contratações | Contagem |
| `m05_precos` | Pesquisa de preços: dois códigos inteiros, dez materiais, trinta códigos sorteados | Contagem e amostra |
| `m06_volume_da_pesquisa_de_precos` | Tamanho do catálogo e estimativa do acervo de preços | Amostra de PDMs |
| `m07_amostra_resultados` | Fornecedores, cancelamentos, regra de mascaramento e natureza fora da tabela da Receita | Amostra |
| `m08_pncp` | PNCP comparado com o Compras.gov.br | Contagem e amostra |
| `m09_prova_de_conceito` | Página local de dois códigos, em `build/prova/` | Contagem |
| `m10_outras_fontes` | Se cada outra fonte responde a um programa | Sondagem |
| `m11_volume_e_tamanho` | Bytes por registro e projeção contra os limites de hospedagem | Medida e projeção |
| `m12_registro_de_chamadas` | Requisições, bloqueios e tempos de resposta | Contagem |
| `m13_causas_de_valor_atipico` | Causa provável de 30 preços marcados com o múltiplo 1,5 e 30 com o 3, lida no registro original | Amostra e leitura |
| `m14_arquivos_do_cnpj` | Onde estão os arquivos do CNPJ, quanto pesam e as tabelas de naturezas jurídicas e de qualificações de sócio (início da fase 1) | Contagem |
| `m15_cruzamento_do_cnpj` | Download do CNPJ de 2026-11, leiaute conferido nos arquivos, CNPJ com letra e classes de mascaramento dos fornecedores da medição 7. Roda em cinco passos, nesta ordem: `baixar` (rede), `conferir`, `repetidos`, `socios` (rede) e `resultado` | Contagem e amostra |
| `m16_fornecedores_da_pesquisa_de_precos` | Forma do identificador dos fornecedores da pesquisa de preços, classes e motivos do mascaramento com o cadastro de 2026-11 e quantos registros de preço ficam com fornecedor mascarado. Lê os registros das medições 5 e 6 só do cache e os arquivos baixados pela 15. Também aplica a regra do nome exibido e conta as respostas do cache que nenhuma medição lê. Quatro passos: `conferir`, `socios` (rede), `nomes` e `resultado` | Contagem |
| `m17_verificacao_de_unidade` | Quantos preços a marca `unidade_a_conferir` alcança na carga local (peça de embalagem e lote com quantidade 1), sensibilidade aos limites e comparação com as causas lidas na medição 13, só do cache | Contagem |
| `m18_ipca` | Série do número-índice do IPCA no IBGE: meses, continuidade, base, conferência com a variação mensal e a anual publicadas, defasagem da publicação e tempo de resposta | Contagem |
| `m19_classificacao` | Classe de material inferida pela descrição (`observatorio/classificar.py`) contra a informada: divisão por compra em treino, validação e teste, comparação entre a consulta ao catálogo, a semelhança e as duas juntas, curva de precisão e cobertura, acerto por classe, trocas, conferências em itens sem código, tempo e memória. Relê do cache as medições 3, 5, 6, 8 e 13, sem rede, e grava o modelo em `dados/derivado/`. Leva cerca de seis minutos. Dois passos à parte: `planilha`, que grava o CSV para a conferência à mão, só em `dados/` ou fora de um repositório, e `avaliar`, que lê o CSV preenchido | Avaliação em amostra |
| `m20_referencias` | Preços de referência da ANP (combustíveis) e da CMED (medicamentos): formatos, colunas, cobertura, conferência da agregação com a planilha oficial, a regra do CAP e o que dá para comparar com as compras do cache. Dois passos: `baixar` (rede, só `www.gov.br`), que guarda os arquivos em `dados/referencias/` com manifesto e não repete pedido, e `medir`, sem rede | Contagem |
| `m21_sancoes_fornecedores` | Sanções do CEIS e do CNEP (`observatorio/sancoes.py`): formato dos arquivos do dia, linhas de pessoa física e de CNPJ, datas, tipos e abrangências; cruzamento com os fornecedores que têm nome nos registros das medições 5 e 6, com a data da compra contra as datas da sanção; e quanto o mascaramento muda a fatia do maior fornecedor em cada código. Quantos fornecedores sem nome têm sanção não é medido, de propósito. Dois passos: `baixar` (rede, só o Portal da Transparência e o servidor da CGU), que guarda os arquivos em `dados/sancoes/` com manifesto e não repete pedido, e `medir`, sem rede, com o cadastro da medição 16 em disco | Contagem |
| `m22_servicos_e_referencias` | Preço de serviço no Compras.gov.br (`observatorio/servicos.py`): catálogo e unidades inteiros, primeira página de preços de 25 códigos escolhidos por regra fixa, critérios, unidades, quantidade 1, fornecedores por classe e quanto cada grupo varia, contra os grupos de materiais do cache. Cinco dos códigos só foram lidos depois de a regra estar escrita. Também tenta de novo o SINAPI, pelo IBGE e pela Caixa, e a FIPE. Dois passos: `baixar` (rede: 39 pedidos ao Compras.gov.br, mais IBGE, Caixa e FIPE), que não repete pedido, e `medir`, sem rede. A série sem fornecedor fica em `dados/servicos/` | Contagem e sondagem |
| `m23_tribunais_e_controle` | O que o TCE-SP, o TCE-RS, o TCU e o Querido Diário publicam. TCE-SP: despesas de um mês em quatro municípios e os arquivos de licitações e contratos, com a pergunta de se há preço unitário pago. TCE-RS: o LicitaCon de 2026 inteiro (`observatorio/licitacon.py`), quanto dá para comparar pelo texto da descrição, gasolina e diesel contra a ANP e classe inferida. TCU: método das listas de sanção e o que o CEIS da medição 21 já traz. Querido Diário: cobertura, licença e tempo. Dois passos: `baixar` (rede: 20 pedidos, 20 minutos, por causa do arquivo do TCE-RS), que guarda os arquivos em `dados/tribunais/` com manifesto e não repete pedido, e `medir`, sem rede, que usa também o CEIS da 21, o modelo da 19 e o resumo da ANP em `dados/` | Contagem e sondagem |
| `m24_bps` | Banco de Preços em Saúde (`observatorio/bps.py`): os CSV anuais de 2020 a 2026 inteiros e as planilhas da página do gov.br. Formato, colunas, licença e atraso; cobertura por ano, esfera e UF; código CATMAT contra o cache; registro da Anvisa contra a lista da CMED da medição 20; compradores e compras que também estão no Compras.gov.br; medianas do mesmo código e unidade nas duas fontes; variação pela regra da medição 22; e onde há dado de pessoa física, só em contagens. Dois passos: `baixar` (rede: 23 pedidos, contando os da exploração), que guarda os arquivos em `dados/bps/` com manifesto e não repete pedido, e `medir`, sem rede, cerca de dois minutos | Contagem |

## Desenho das amostras

As amostras de itens e de resultados têm dois estágios. Primeiro, dias sorteados dentro de
cada mês. Depois, para cada dia, uma consulta devolve o total de páginas, e as páginas da
amostra são repartidas entre os dias na proporção desse total e sorteadas sem reposição.

É uma amostra por conglomerado: só entram os dias sorteados, e uma página traz itens
vizinhos, muitas vezes da mesma compra. Os intervalos de 95% reamostram páginas inteiras.
Eles captam a variação entre páginas, não a variação entre dias que ficaram de fora.

## Módulos de apoio

- `coleta.py`: cliente HTTP com catálogo de fontes, teto, intervalo, cache e parada. Só faz
  pedidos de leitura: GET e PROPFIND, este para listar pastas WebDAV. Arquivos grandes usam o
  GET em fluxo, sem cache e sem guardar a resposta inteira na memória.
- `amostra.py`: sorteios com semente fixa e intervalo por reamostragem de páginas.
- `documento.py`: normalização e validação de CNPJ, numérico ou alfanumérico, com dígito
  verificador, e do formato de CPF. É a única regra do projeto para o documento do fornecedor.
- `privacidade.py`: mascaramento de pessoa física, MEI e CNPJ de uma pessoa só, pela natureza
  jurídica e pelo quadro de sócios do cadastro do CNPJ; classes sem nome para fornecedor
  estrangeiro e identificador não reconhecido; e o nome exibido quando a compra traz mais de uma
  razão social.
- `cadastro_cnpj.py`: leitura em fluxo dos arquivos de Empresas, Simples e Sócios da Receita.
  Saem só a natureza jurídica, a opção pelo MEI e o número e o tipo de sócio por CNPJ de
  fornecedor, contando só as qualificações de sócio ou titular, e contagens da forma de cada
  campo. Razão social, nome e documento não são guardados nem gravados. A exceção é a razão
  social do cadastro dos fornecedores que a regra já exibe, para o nome exibido; ela fica só na
  memória do passo que a usa.
- `arquivos_cnpj.py`: download dos arquivos do CNPJ por arquivo `.parcial`, conferido pelo
  tamanho da listagem e pelo CRC do zip, com manifesto e SHA-256; e leitura sem gravar, para os
  sócios. Conexão que cai no meio continua do byte em que parou, com o etag da listagem conferido.
- `texto.py`: escape de HTML, neutralização de células de CSV e padronização de unidade.
- `estatistica.py`: quartis e regra de valor atípico.
