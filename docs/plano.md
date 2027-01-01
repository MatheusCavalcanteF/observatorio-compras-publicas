# Plano do Observatório de Compras Públicas

Nome provisório. Este documento fecha a etapa de investigação: o que as fontes de dados
entregam de verdade, o que dá para construir com elas a custo zero e em que ordem.

Coleta das medições: 13 de novembro de 2026. A medição 13 leu registros originais em 25 de
novembro de 2026, e a medição 14, primeira da fase 1, listou os arquivos do CNPJ em 26 de
novembro de 2026; em 27 de novembro foi decidida a regra de mascaramento pelo cadastro, e a
mesma medição leu a tabela de qualificações de sócio. Em 28 de novembro, a medição 15 baixou os
arquivos do CNPJ de 2026-11 e os cruzou com a amostra de fornecedores, e a medição 16 cruzou com
eles os fornecedores da pesquisa de preços já guardada no cache. Todo número abaixo sai de um script de
`investigacao/`, indicado entre colchetes, e o resultado completo está em
`investigacao/resultados/`. "Contagem" é o total que a própria fonte informa. "Amostra" é
estimativa, com o tamanho ao lado.

## O problema

Órgãos públicos compram os mesmos itens por preços muito diferentes, e quem quer comparar
esbarra em três coisas: os dados estão espalhados por sistemas, a mesma mercadoria aparece
em unidades diferentes, e a maior parte dos itens não traz um código que diga o que foi
comprado. A pergunta que o site quer responder é simples: esse preço faz sentido perto do
que outros órgãos pagaram, e quem forneceu?

## O que as medições mostraram

### 1. Há duas fontes úteis, e elas não entregam a mesma coisa

**Compras.gov.br, dados abertos** (`dadosabertos.compras.gov.br`), sem chave nem cadastro.
Dois módulos interessam:

- *Contratações*: itens e resultados das compras feitas no sistema pela Lei 14.133. O
  histórico começa em agosto de 2021 e soma 3.026.049 linhas de itens incluídas em 2025
  (contagem) [m01, m11].
- *Pesquisa de preços*: preço unitário praticado, já com código de catálogo, unidade de
  fornecimento, marca, órgão, município e esfera. Só aceita consulta por código de item ou
  por padrão descritivo de material (PDM).

**PNCP** (`pncp.gov.br`), o portal nacional que recebe as contratações de todos os sistemas.
Aceitou o identificador do projeto sem bloqueio [m08].

O Compras.gov.br é um pedaço do PNCP. Em três dias sorteados (execução de 29/12/2026), o PNCP
recebeu 4.117, 5.007 e 5.837 contratações; o Compras.gov.br tinha 25%, 16% e 24% delas
(contagem) [m08]. Numa amostra de 1.959 contratações do PNCP nesses dias:

| Esfera | Parcela das contratações | Vieram do Compras.gov.br |
|---|---|---|
| Municipal | 70% (1.365) | 8% |
| Estadual | 14% (282) | 39% |
| Federal | 11% (222) | 95% |
| Outras | 5% (90) | |

Essa amostra tem 126 sistemas de origem diferentes e 761 municípios. Três dias não
representam o ano, e a amostra é de páginas inteiras, então os percentuais servem como
ordem de grandeza.

**Contagem dupla.** As 459 contratações da amostra que o PNCP atribui ao Compras.gov.br
estavam todas no Compras.gov.br com o mesmo número de controle, e nenhuma das 1.500 de
outros sistemas estava [m08]. A regra para não contar duas vezes é usar o número de controle
do PNCP como chave da contratação e, quando houver as duas fontes, ficar com o registro do
Compras.gov.br, que é mais rico.

#### Cobertura municipal na amostra

A execução de 29/12/2026 de `investigacao.m08_pncp` preencheu o bloco
`cobertura_municipal_na_amostra` sem pedidos extras às fontes [m08]. O bloco traz apenas
contagens da esfera municipal, por dia e no conjunto dos três dias sorteados (`2025-12-23`,
`2026-02-02` e `2026-10-07`).

- **Integridade do cruzamento.** A comparação fechou completa (`comparacao_completa = true`):
  0 linhas municipais sem chave válida, 0 chaves com conflito, 0 contratações sem código
  municipal válido e 0 inconclusivas. O número de controle identifica a contratação em toda
  a janela, e a correspondência no Compras.gov.br prevalece sobre a indicação do sistema de
  origem.
- **Contratações municipais.** Das 1.365 contratações municipais nos três dias, 106 foram
  encontradas no Compras.gov.br (8%) e 1.259 vieram de outros sistemas sem correspondência
  (92%) — por dia, 16 contra 332 em 23/12/2025 (348 ao todo), 47 contra 399 em 02/02/2026
  (446) e 43 contra 528 em 07/10/2026 (571).
- **Códigos de município no formato IBGE.** Dos 761 códigos distintos observados no
  período, 700 apareceram só nos outros sistemas, 12 nos dois grupos e 49 só no
  Compras.gov.br. Por dia, foram 208 só nos outros sistemas e 0 comuns em 23/12/2025; 266 e
  1 comum em 02/02/2026; e 350 e 6 comuns em 07/10/2026 (a soma dos dias repete municípios).
  Os códigos são os do órgão na amostra, conferidos apenas por formato, sem validação na
  malha territorial do IBGE, e `codigos_so_nos_outros_sistemas` exclui qualquer código
  observado no grupo de referência, no inconclusivo ou em descartes. Esses 700 valem só para
  a amostra de 40 páginas dos três dias e não medem o ganho de municípios em toda a carteira
  do site.
- **Itens municipais nas 80 contratações sorteadas.** Nas primeiras páginas de itens, o grupo
  `encontradas_no_compras_gov` teve 6 itens distintos sem conflito (0 sem número, 0
  conflitantes), sendo 2 materiais, 2 com unidade preenchida e 0 com código de catálogo
  positivo, unidade preenchida e resultado ao mesmo tempo. Em
  `outros_sistemas_sem_correspondencia`, foram 379 itens distintos sem conflito (0 sem
  número, 0 conflitantes), sendo 287 materiais (287 com unidade preenchida) e 0 com código
  de catálogo positivo, unidade preenchida e resultado simultaneamente. Pelo critério atual
  do site, os outros sistemas acrescentam municípios e contratações na amostra, mas zero
  itens municipais diretamente comparáveis sem classificação de texto livre e conferência de
  embalagem e preço pago. A contagem não identifica fornecedores e não incorpora item à
  comparação de preços.

### 2. O código de catálogo sumiu de um dos módulos em abril de 2026

A medição de partida deste projeto dizia que 31% dos itens tinham código de catálogo. O
número estava certo e a leitura estava errada: ele mistura dois períodos.

No módulo de contratações, a classe 7510 (artigos de escritório) tinha entre 3.374 e 8.744
itens por mês de janeiro de 2025 a abril de 2026. O último dia com algum item é 17 de abril
de 2026. De maio a outubro a contagem é zero, com o total de itens do módulo normal
(contagem) [m04]. Na amostra de itens [m03], de 45.513 itens:

| Itens incluídos | Com código de catálogo | Intervalo de 95% | Itens |
|---|---|---|---|
| Até 17/04/2026 | 79% | 70% a 87% | 18.477 |
| Até 17/04/2026, só material | 86% | 78% a 92% | 16.097 |
| Até 17/04/2026, só serviço | 35% | 22% a 50% | 2.380 |
| De 18/04/2026 em diante | 0% | | 27.036 |

Os códigos não deixaram de existir. Em 8 compras posteriores ao corte, sorteadas entre as que
aparecem com o código 462824 na pesquisa de preços, os 18 itens conferidos estavam no módulo
de contratações, e 16 deles sem código [m04]. A causa do corte não foi identificada.

Consequência: a fonte da primeira versão é a pesquisa de preços, não o módulo de
contratações.

No PNCP o campo equivalente quase não é preenchido: em 29/12/2026, apenas 0,2% (1 de 540
itens de 80 contratações sorteadas; na coleta anterior de novembro de 2026 eram 6% de 499)
trazia código de catálogo [m08]. A Transparência Brasil chegou a conclusão parecida
para medicamentos: de 144.814 itens (R$ 36 bilhões homologados), 7% do valor tinha
identificação completa pelo catálogo
([relatório de abril de 2025](https://www.transparencia.org.br/downloads/publicacoes/medicamentos_registrados_no_pncp.pdf)).

### 3. Datas, paginação e atraso

- **O "vazio" de setembro.** Na consulta de itens, a data final não entra no intervalo.
  Pedir de 12/08 a 12/08 devolve zero; de 12/08 a 13/08 devolve os 15.198 itens do dia 12. Os
  dias 1, 2 e 3 de setembro de 2026 têm 18.366, 18.589 e 18.693 itens quando consultados
  assim (contagem) [m01]. Não há vazio. Não dá para provar como foi feita a consulta original,
  mas a de um dia só devolve zero em qualquer data.
- **Na consulta de resultados a data final entra.** O mesmo intervalo de 12/08 a 12/08
  devolve 9.647 resultados [m01]. Janelas vizinhas mal montadas perdem um dia numa consulta e
  contam um dia em dobro na outra.
- **O que cada data significa.** `dataInclusaoPncp` é quando o item entrou no PNCP e é o
  filtro da consulta de itens. `dataResultado` é a data da homologação. `dataAtualizacaoPncp`
  muda a cada alteração. Na pesquisa de preços, `dataCompra` é a data da compra.
- **Atraso.** Em 13/11/2026 o módulo de contratações só tinha dados até 31/10/2026: treze
  dias sem nada, o que sugere carga em lotes [m01]. A pesquisa de preços tinha compras até
  09/11/2026 [m05]. Entre a inclusão do item e o resultado passam 34 dias na mediana e 85 no
  percentil 90 (amostra, 30.959 itens) [m03]. Um preço leva semanas para existir.
- **Paginação.** O máximo é 500 registros por página; 501 é recusado. Páginas fundas ficam
  lentas: a página 672 de uma consulta de um mês levou 33 segundos, e a página 5.615 de uma
  consulta de um ano não respondeu em 90 segundos [m01, m12]. A coleta deve usar janelas de um
  dia.
- **Limite de requisições.** Em 883 chamadas ao Compras.gov.br e 164 ao PNCP, com um segundo
  de intervalo, nenhuma resposta 429 ou 403 e nenhum cabeçalho de limite [m12]. O limite real
  não foi encontrado, porque o ritmo não foi forçado.
- **Linhas não são itens.** A consulta de itens devolve linhas, e o mesmo item pode vir em
  mais de uma: 58.687 linhas eram 45.513 itens, e 11.511 itens tinham mais de uma linha,
  quase sempre uma sem resultado e outra com [m03]. A chave do item é `idCompraItem`, e é
  preciso escolher a linha.

### 4. Unidades e dispersão de preço

- No módulo de contratações a unidade é texto livre: 1.253 formas escritas na amostra, 1.190
  depois de padronizar caixa, acento e espaços. "Unidade" aparece de quatro jeitos [m03].
- Na pesquisa de preços a unidade vem em três campos (sigla, capacidade e medida), o que
  permite separar "embalagem de 200 g" de "quilograma". Mas a capacidade vem zerada em parte
  dos registros: 1.938 de 5.060 no milho em conserva [m05].
- **Milho verde em conserva (462824):** 5.060 registros, 19 unidades. Por quilograma, só com
  as compras de critério confirmado como preço unitário, a mediana é R$ 16,82 e metade dos
  preços fica entre R$ 13,84 e R$ 20,26 (1.580 preços). O menor é R$ 0,01 e o maior,
  R$ 166,67 [m05]. Com as 166 compras de critério não confirmado, seriam 1.746 preços, com
  mediana de R$ 16,50 e metade entre R$ 13,49 e R$ 20,00 [m05].
- **Pneu 215/55 R17 (619112):** 350 registros. Nos 340 de critério confirmado como preço
  unitário, mediana de R$ 552, com metade dos preços entre R$ 320 e R$ 1.370 [m05]. A faixa
  larga dentro de um código tão específico sugere que o código não separa tudo o que importa
  no preço.
- **Em 30 códigos sorteados** entre os que tiveram preço na amostra: 23 têm mais de uma
  unidade. No maior grupo de cada código (27 grupos com 20 preços ou mais), o maior preço é
  96 vezes o menor na mediana dos códigos, mas o terceiro quartil é só 1,8 vez o primeiro
  [m05]. O miolo da distribuição é estreito; os extremos é que são enormes. Mediana e quartis
  são a estatística certa, e mínimo e máximo sozinhos enganam.
- **Critério de julgamento.** Na pesquisa de preços, o campo `criterioJulgamento` mistura
  letras do sistema antigo com números do PNCP. Nos 14.554 itens de compra lidos pela
  medição 5, ele vem como V (9.148), 1 (3.362), D (331), 2 (169), 0 (1.044) ou vazio (500)
  [m05]. Quando a compra também está na amostra do módulo de contratações, que traz o nome do
  critério, 1 e V aparecem como menor preço (93 e 67 registros), D como maior desconto (10) e
  0 como "não se aplica" (15) [m05]. O 2 não aparece nesse cruzamento; no módulo de
  contratações, o critério de número 2 do PNCP se chama "Maior desconto". O percentual de
  desconto não basta para separar: o 2 vem com percentual zero.
- **Só entra o preço unitário confirmado.** Os quartis e a regra de valores atípicos usam só
  as compras de critério V ou 1 sem percentual de desconto. Maior desconto (D, 2, ou V e 1 com
  percentual acima de zero) e critério não confirmado (0 ou vazio, com ou sem percentual)
  ficam fora e são contados à parte. Um valor fora dessa lista
  interrompe a coleta, para que a classificação seja revista. Em gasolina, 183 dos 500
  registros mais recentes vêm de compras julgadas por maior desconto, e há "preço unitário"
  de R$ 14.554.400 por litro; outros 120 têm critério não confirmado [m05]. Mesmo só com o
  preço unitário confirmado, ainda há gasolina a R$ 1.605.100 por litro: separar o critério
  não dispensa a regra [m05].
- **Outras armadilhas** [m07, amostra de 19.608 resultados]: 347 resultados cancelados; 0,4%
  dos itens com mais de um fornecedor; 47 preços abaixo de um centavo; nenhum em moeda
  estrangeira. Na amostra de itens [m03], 14% têm orçamento sigiloso e 1.674 de 45.513 foram
  anulados, revogados ou cancelados.
- O campo de categoria do item vem com o mesmo valor ("Informática (TIC)") nos 45.513 itens
  da amostra, de panela a medicamento. Não serve para nada [m03].
- Somar valores estimados não funciona sem tratamento: um único item responde por 98,5% do
  valor estimado da amostra [m03].

### 5. Privacidade: o dado vem aberto demais

- A fonte publica o CPF inteiro do fornecedor pessoa física: os 428 resultados de pessoa
  física na amostra trazem 11 dígitos sem máscara [m07]. O site nunca exibe nem redistribui
  esse campo.
- 9,5% dos 19.006 resultados de pessoa jurídica são de empresário individual, caso em que a
  razão social é o nome da pessoa. Somando pessoa física, 11% dos resultados [m07].
- Procurar número de documento na razão social só encontra 44% desses empresários [m07].
- A pesquisa de preços não informa a natureza jurídica. A regra adotada para ela é exibir
  o nome só quando a razão social tem marca de sociedade (LTDA, S.A., EIRELI, cooperativa e
  semelhantes) e mascarar o resto. Testada onde a natureza jurídica é conhecida, essa regra
  não exibiu nenhum dos 1.802 empresários individuais e exibiu 99% das demais pessoas
  jurídicas [m07]. É uma amostra: o resultado não garante zero no acervo inteiro. Por isso,
  desde 25/11/2026 essa regra não basta para exibir nome (ver "Decisões").

### 6. Os arquivos do CNPJ estão num compartilhamento de arquivos da Receita

O cruzamento com o cadastro do CNPJ decide quem é empresário individual ou MEI, e só depois
dele um nome de fornecedor pode aparecer. Na sondagem de 13/11 o caminho antigo dos arquivos
devolveu 404 [m10]. A [página do gov.br sobre esses dados](https://www.gov.br/receitafederal/pt-br/assuntos/orientacao-tributaria/cadastros/consultas/dados-publicos-cnpj)
pediu autenticação quando lida em 26/11/2026, então o endereço foi seguido a partir do próprio
domínio de arquivos:

- A raiz de `arquivos.receitafederal.gov.br` redireciona para um compartilhamento público de
  arquivos chamado "Publico". A listagem das pastas só sai por WebDAV (pedido PROPFIND), sem
  conta e sem chave; o cliente de coleta passou a aceitar esse método, só para leitura [m14].
- Os arquivos ficam em `Dados/Cadastros/CNPJ`, uma pasta por mês: 43 meses, de 2023-05 a
  2026-11. Na mesma pasta há um `cnpj.tar.gz` de 64 GB, de 28/01/2026, que não foi aberto
  [m14].
- O mês mais recente, 2026-11, foi gravado em 16/11/2026: 37 arquivos, 7,87 GB [m14].

| Grupo | Arquivos | Tamanho | Uso na fase 1 |
|---|---|---|---|
| Empresas | 10 | 1,40 GB | Cruzamento: natureza jurídica de cada CNPJ |
| Simples | 1 | 314 MB | Cruzamento: opção pelo MEI |
| Naturezas | 1 | 1,6 KB | Cruzamento: nome de cada código de natureza jurídica |
| Estabelecimentos | 10 | 5,46 GB | Não usado: endereço e situação de cada estabelecimento |
| Sócios | 10 | 699 MB | Cruzamento: número e tipo de sócio por CNPJ, lido em fluxo, sem gravar nome nem documento |
| Qualificações | 1 | 980 bytes | Cruzamento: quais linhas do quadro de sócios são de sócio |
| Outras tabelas | 4 | 69 KB | Não usado |

O cruzamento precisa de 2,41 GB por mês: 1,71 GB para natureza jurídica e opção pelo MEI e
699 MB de sócios [m14]. A listagem traz tamanho, data e etag de cada
arquivo, mas nenhuma soma de verificação [m14]. A conferência do download fica com o tamanho
da listagem e com o CRC que cada arquivo zip já guarda.

A tabela de naturezas tem 92 códigos, e sete descrevem uma pessoa só [m14]: 2135 Empresário
(Individual), 2305 e 2313 Empresa Individual de Responsabilidade Limitada, 2321 Sociedade
Unipessoal de Advocacia, 4014 Empresa Individual Imobiliária, 4090 Candidato a Cargo Político
Eletivo e 4120 Produtor Rural (Pessoa Física). A regra decidida em 25/11 fala em empresário
individual e MEI, o que cobre o 2135 e a opção pelo MEI, não os outros seis. A sociedade
limitada unipessoal não tem código próprio: fica dentro de 2062, Sociedade Empresária Limitada.
A regra de 27/11 cobre os sete códigos e a sociedade limitada de um sócio só (ver "Decisões").

O quadro de sócios lista também quem não é sócio. A tabela de qualificações tem 68 códigos, e 28
descrevem sócio ou titular, como Sócio, Sócio-Administrador e Titular Pessoa Física; os outros 40
são administrador, diretor, procurador, conselheiro, beneficiário final e afins [m14].

O dicionário de colunas não estava nas pastas de documentos listadas (`Documentos`, `Manuais` e
`Técnicos`). Por isso as colunas foram conferidas nos próprios arquivos de 2026-11, em
28/11/2026, pela forma de cada campo e nunca pelo conteúdo [m15]:

- **Download.** Empresas, Simples e Naturezas: 12 arquivos, 1,71 GB, baixados em 6 minutos
  nesta máquina, uma tentativa cada. Tamanho, Content-Length e etag bateram com a listagem, e
  o CRC de cada zip conferiu. Rodar de novo não baixou nada e custou só a listagem.
- **Leiaute.** 71.068.586 linhas em Empresas, 51.328.896 no Simples e 28.671.796 nos sócios,
  todas com o número de colunas esperado (7, 7 e 11), um único arquivo deflate por zip. A
  natureza jurídica tem sempre 4 dígitos, em 91 códigos, todos na tabela; só o 2194 não tem
  nenhuma empresa. A opção pelo MEI é sempre S ou N, sem vazio. O tipo de sócio é sempre 1, 2
  ou 3, e todas as qualificações do quadro estão na tabela de 68 códigos.
- **Codificação.** O Simples é todo ASCII. Empresas tem 10.243 bytes fora do ASCII e os sócios,
  36; nenhum de 0x80 a 0x9F e nenhum formando UTF-8 válido, o que é compatível com latin-1.
- **CNPJ com letra.** Nenhum CNPJ básico alfanumérico em Empresas, no Simples ou nos sócios
  de 2026-11.
- **Chave.** Nenhum CNPJ básico se repete no Simples. Em Empresas, um aparece em duas linhas
  seguidas do mesmo arquivo, com razão social, natureza jurídica, qualificação do responsável e
  porte diferentes; ele não está na amostra. Pela decisão de 28/11, CNPJ básico repetido fica
  mascarado como sem confirmação de pessoa jurídica (ver "Decisões").
- **Fora da tabela, sem efeito no mascaramento.** A qualificação do responsável, em Empresas,
  traz o código 36 em 1.605 linhas, e ele não está na tabela de qualificações.
- **Sócios em fluxo.** Os 10 arquivos (699 MB) foram lidos direto da resposta, sem gravar, em
  211 segundos. A memória do processo foi de 31 MiB antes da leitura a 45 MiB no pico.

Com esse cadastro, a medição 15 classificou os 3.887 CNPJs distintos da amostra de resultados
da medição 7 (3.860 CNPJs básicos). Todos estão na base, nenhum com natureza fora da tabela e
nenhum entre os CNPJs repetidos. Pelas regras de 27 e 28/11, 1.405 (36%) ficam visíveis e
2.482 mascarados [m15]:

| Classe | Motivo | Fornecedores |
|---|---|---|
| CNPJ de uma pessoa | Limitada com um sócio só, pessoa física | 1.996 |
| Empresário individual | Natureza 2135 sem opção pelo MEI | 245 |
| Empresário individual | Natureza 2135 com opção pelo MEI | 232 |
| Empresário individual | Opção pelo MEI com natureza 2062 | 1 |
| Empresário individual | O cadastro exibiria; natureza 2135 na compra e razão social de firma individual | 6 |
| Empresário individual | O cadastro exibiria; natureza 2135 na compra | 1 |
| Empresário individual | O cadastro exibiria; razão social de firma individual | 1 |
| Pessoa jurídica | Limitada com mais de um sócio | 1.063 |
| Pessoa jurídica | Limitada cujo único sócio é pessoa jurídica | 89 |
| Pessoa jurídica | Outras naturezas | 253 |

A natureza informada no registro da compra bate com a do cadastro em 3.843 fornecedores e
difere em 44; em 36 deles, era 2135 na compra e é 2062 no cadastro. Só pelo cadastro, 1.413
ficariam visíveis. Oito deles têm sinal de uma pessoa só no registro da compra: sete eram
2135 na data da compra e hoje são limitada com mais de um sócio ou com sócio pessoa jurídica,
e um tem razão social no formato de firma individual. Como o nome exibido sai do registro da
compra, a regra de 28/11 mascara os oito.

### 7. Na pesquisa de preços, sete em cada dez preços ficam sem nome de fornecedor

A pesquisa de preços é a fonte da primeira versão e não informa natureza jurídica nem tipo de
pessoa. Fora o cadastro, o único sinal de uma pessoa só que ela dá é a razão social. A medição
16 cruzou com o cadastro de 2026-11 os registros que as medições 5 e 6 já tinham lido, sem nova
consulta ao Compras.gov.br: 15.005 registros distintos, de compras de 01/12/2021 a 11/11/2026
[m16]. A chave do registro é `idItemCompra`. `idCompraItem` se repete em 90 itens de compra que
têm mais de um registro.

- **Identificador.** 14.801 registros trazem CNPJ válido, todos numéricos (4.908 CNPJs). 197 trazem
  CPF (122 distintos). Sete trazem outra coisa: em cinco, a palavra ESTRANGEIRO no lugar do
  documento; num, duas letras e nove dígitos; noutro, nove dígitos. Nenhum veio vazio nem
  mascarado. Pela decisão de 28/11, os cinco são fornecedor estrangeiro e os outros dois,
  identificador não reconhecido, os dois sem nome e nenhum como pessoa física. Como ESTRANGEIRO
  não aponta um fornecedor só, cada registro conta como um. Na amostra de resultados do módulo de
  contratações, que informa o tipo de pessoa, todo identificador fora de CNPJ válido e de CPF é de
  pessoa estrangeira: 174 resultados [m07]. Os dois não reconhecidos da pesquisa de preços
  provavelmente também são, mas ela não informa o tipo de pessoa.
- **Cadastro.** Os 4.873 CNPJs básicos estão todos no arquivo de Empresas. Nenhum tem natureza fora
  da tabela, nenhum é o CNPJ repetido, e todas as limitadas têm quadro de sócios.

Dos 5.037 fornecedores, 1.383 (27%) ficam visíveis e 3.654 mascarados [m16]:

| Classe | Motivo | Fornecedores | Registros de preço |
|---|---|---|---|
| CNPJ de uma pessoa | Limitada com um sócio só, pessoa física | 2.884 | 9.284 |
| CNPJ de uma pessoa | Natureza 2305 | 2 | 2 |
| Empresário individual | Natureza 2135 sem opção pelo MEI | 508 | 1.310 |
| Empresário individual | Natureza 2135 com opção pelo MEI | 125 | 182 |
| Empresário individual | Opção pelo MEI com natureza 2062 | 1 | 2 |
| Empresário individual | O cadastro exibiria; razão social de firma individual | 5 | 9 |
| Pessoa física | CPF | 122 | 197 |
| Fornecedor estrangeiro | ESTRANGEIRO no lugar do documento | 5 | 5 |
| Identificador não reconhecido | Duas letras e nove dígitos, ou nove dígitos | 2 | 2 |
| Pessoa jurídica | Limitada com mais de um sócio | 1.163 | 3.431 |
| Pessoa jurídica | Limitada cujo único sócio é pessoa jurídica | 91 | 226 |
| Pessoa jurídica | Outras naturezas | 129 | 355 |

Mascarar tira o nome, não o preço. Mesmo assim, 10.993 dos 15.005 registros (73%) ficam com
fornecedor mascarado, e 9.819 dos 12.904 de preço unitário (76%). Há 55 códigos com pelo menos
20 preços unitários. Neles, a parcela de preços com fornecedor mascarado vai de 18% a 100%, com
mediana de 80%, e passa da metade em 48 [m16]. A lista de fornecedores de um item vai mostrar
poucos nomes e uma linha grande de "CNPJ de uma pessoa (n)".

A razão social pesou pouco. 274 fornecedores têm razão social no formato de firma individual, e
o cadastro já mascarava 269 deles. Ela sozinha mascarou 5 fornecedores e 9 registros. A regra
que a prova de conceito usa hoje, só pela razão social, exibiria 4.012 fornecedores, com 12.396
registros. Com o cadastro, 2.670 deles viram CNPJ de uma pessoa, quase todos limitadas de um
sócio só com marca de sociedade na razão social, e 3 viram empresário individual [m16]. O número
4.012 aparece duas vezes por coincidência: são 4.012 fornecedores pela regra antiga e 4.012
registros com fornecedor visível pela regra atual.

O cadastro também libera nomes. 44 fornecedores que a regra só pela razão social deixava sem
confirmação, porque a razão social não tem marca de sociedade, ficam visíveis: 34 limitadas de
dois ou mais sócios, 4 associações, 3 cooperativas, 2 sociedades anônimas e 1 órgão do
legislativo municipal [m16]. Em 19 deles a razão social traz uma palavra de ramo ou de empresa,
como comércio ou supermercado, de uma lista fixa do script; em 25, não. Sem essa palavra, só
lendo a razão social dá para saber se ela é nome de pessoa, e a leitura não foi feita, porque o
script não mostra razão social. Entre os 1.339 que as duas regras exibem, 367 também não têm
essa palavra [m16]. A regra de 27/11 exibe a limitada de vários sócios mesmo quando a razão
social traz o nome deles.

205 CNPJs aparecem com mais de uma razão social, 202 mesmo depois de tirar acento, pontuação e
caixa. Em 37, uma razão social tem formato de firma individual e a outra não; a regra mascara
esses fornecedores em todos os registros, e a medição para se algum deles ficar visível. Vinte
ficam visíveis e, pela decisão de 28/11, mostram a razão social do cadastro de 2026-11. Todos os
20 a têm, nenhuma com sinal de uma pessoa só, e em 18 ela é igual a uma das da compra, tirando
acento, pontuação e caixa. Nenhum dos 1.353 CNPJs básicos exibidos tem a razão social do
cadastro no formato de firma individual [m16].

O passo local, que lê Empresas e Simples em disco e confere o SHA-256, levou 16 minutos, com pico
de 113 MiB. Os sócios foram lidos em fluxo em 246 segundos, com 10 requisições à Receita e pico
de 83 MiB. Os dois passos rodaram ao mesmo tempo enquanto os sócios eram lidos, então o tempo
do passo local pode ter subido um pouco. A leitura da razão social do cadastro, só para os
exibidos, levou 108 segundos, com pico de 90 MiB [m16].

### Revisão das embalagens em 27/12/2026

Repetimos as consultas das medições 5 e 6. As 112 respostas trouxeram 15.426 registros, 15.279 depois de juntar as versões.
As primeiras páginas mudam. Para separar o efeito da regra do efeito da data, aplicamos à mesma coleta a regra de embalagem
anterior a `903c9a4` e a atual. As porcentagens descrevem só esses registros.

| Medida | Antes de excluir embalagens ambíguas | Depois |
|---|---:|---:|
| Preços unitários positivos nas estatísticas | 13.135 | 12.312 |
| Grupos de código e unidade com 20 preços ou mais | 85 | 72 |
| Preços nesses grupos | 10.597 | 10.104 |
| Valores atípicos | 281 | 272 |
| Avisos de unidade, peça e lote | 23 e 27 | 23 e 27 |
| Mediana da fatia do maior fornecedor por registros | 9,09% | 8,61% |
| Mediana da fatia do maior fornecedor por valor | 30,45% | 29,74% |
| Grupos que também têm dez compras ou mais | 79 | 67 |
| Terceiro quartil da razão Q3/Q1 por preço e por compra | 3,21 e 2,97 | 3,21 e 2,95 |

- **Medição 17.** Os 823 preços excluídos estavam em embalagens sem capacidade. Desses, 493 participavam de grupos
  com pelo menos 20 preços. Localizamos os 56 casos da medição 13 uma vez cada. Um ficou num grupo de cinco preços
  pelas duas regras. Dos 55 avaliados, 12 receberam aviso, 11 por unidade e um por especificação, conforme a leitura original.
- **Medição 21.** A fatia inclui todos os fornecedores, inclusive os sem nome. A revisão dispensou o cadastro da Receita e não
  refez as contas de visibilidade nem o cruzamento com sanções. A regra de embalagem não filtra o cruzamento.
- **Medição 22.** Os limites históricos de 3,12 e 2,46 aceitariam 45 dos 67 grupos de materiais. Os quartis desta coleta
  aceitariam 47. A maior parte da diferença em relação aos limites históricos já existia antes de excluir as embalagens.
  A revisão não substitui a amostra de serviços, nem repete as consultas ao SINAPI e à FIPE.

### Conferência de preços em 27/12/2026

A partir do cache da revisão das embalagens, rodamos `python -m investigacao.conferencia_dos_precos baixar`
e depois `python -m investigacao.conferencia_dos_precos medir` sem rede. Foram 52 respostas, três do módulo legado.
Excluímos os casos já lidos na medição 13. Com a semente 2712, sorteamos um código e um registro por combinação de
região, volume e embalagem disponível, sem repetir a unidade compradora. Acrescentamos três por aviso de peça, lote
e valor atípico sem aviso de unidade. A amostra contém 49 unidades compradoras, 31 códigos e 16 classes. As compras
vão de 14/02/2022 a 08/12/2026. Não havia embalagem ambígua com 120 registros ou mais em nenhuma das cinco regiões.

| Registros do código e unidade na carga | Conferidos | Preço igual ao resultado | Sem conclusão |
|---|---:|---:|---:|
| Até 19 | 15 | 15 | 0 |
| 20 a 119 | 20 | 18 | 2 |
| 120 ou mais | 14 | 14 | 0 |

Em 27 consultas o mesmo item apareceu mais de uma vez e a primeira linha não trazia preço de resultado.
Em 26 delas só uma linha com valor tinha quantidade compatível. Uma consulta continuou ambígua. Em outro item,
a única resposta não tinha preço. O preço em conferência não participa da escolha. A coincidência do valor
não confirma a unidade, pois o mesmo erro pode constar nas duas fontes.

Dos 56 preços da leitura anterior, 55 ainda entram na avaliação. Dos quatro avisos de peça, os quatro tinham causa
de unidade. Dos oito de lote, sete tinham essa causa e um era diferença de especificação. Outros dez casos de unidade
ficaram sem aviso. Essa leitura orientou os limites da regra. A fração de um aviso indevido em 12 descreve só essa
leitura, sem estimar o erro nos 49 itens novos ou no acervo.

## O que já existe

Lido nas páginas públicas em 13/11/2026, sem criar conta e sem passar por login.

| Ferramenta | O que é | Acesso | Lacuna para quem quer comparar |
|---|---|---|---|
| [Pesquisa de Preços do Compras.gov.br](https://www.gov.br/compras/pt-br/sistemas/conheca-o-compras/pesquisa-de-precos) | Consulta oficial de preços praticados | Versão completa com login de gestor público; a página cita uma versão sem login e os dados abertos | Feita para o comprador montar um orçamento, não para o cidadão comparar órgãos. Só compras do Compras.gov.br |
| [Banco de Preços em Saúde](https://www.gov.br/saude/pt-br/acesso-a-informacao/banco-de-precos) | Compras de medicamentos e dispositivos médicos | Consulta aberta; um CSV por ano no portal de dados abertos do SUS [m24] | Só saúde, e só de quem registra: 153 municípios em 2026 |
| [Banco de Preços](https://www.bancodeprecos.com.br/) | Serviço comercial de pesquisa de preços | Assinatura | Pago e fechado |
| [Effecti](https://effecti.com.br/) | Serviço comercial para quem vende ao governo | Pago | Outro público: o fornecedor |
| MCP Compras.gov.br | Conector que expõe as APIs do Compras.gov.br a outros programas | Código aberto, [listado em catálogo de terceiros](https://glama.ai/mcp/servers/uq9akwun4a) | É ferramenta de programador, sem página para leitura |
| pypncp | Biblioteca de acesso ao PNCP | Não foi possível ler a página do pacote | Não avaliada |

O teste com dez materiais variados foi feito no que é público e automatizável, a API da
pesquisa de preços [m05]: pneu de veículo automotivo (30.731 registros), gasolina (2.486),
óleo diesel (3.830), arroz beneficiado (13.721), leite em pó (9.093), microcomputador
(7.832), cimento Portland (4.826), dipirona sódica (95), água mineral natural (21.916) e papel
reciclado (nenhum). As interfaces com login não foram testadas.

A lacuna que sobra: nenhuma ferramenta aberta mostra, para qualquer pessoa e sem cadastro, a
distribuição de preços de um item separada por unidade, com o link para cada compra, a regra
de marcação explicada e uma medida da qualidade do dado publicado.

## Classificação de itens sem código

`observatorio/classificar.py` decide a classe pela descrição, em dois passos:

1. **Consulta ao nome do catálogo.** A classe sai do nome de PDM ativo mais longo que abre o texto, se ele está em
   uma classe só e termina num limite: o fim do texto, um separador ou o rótulo de uma característica do catálogo,
   como em "Suco apresentação: concentrado". O nome é comparado inteiro, com números, "com" e "sem". Os 400 nomes
   que estão em mais de uma classe não decidem nada, mesmo quando há um nome mais curto de uma classe só.
2. **Semelhança de texto**, onde a consulta não responde. Compara a descrição com itens de classe conhecida e
   nomes do catálogo por TF-IDF e cosseno. Exige semelhança de 0,50 ou mais e 0,10 de distância para a segunda
   classe.

A medição 19 confere isso com os itens da amostra que têm código, todos de antes do corte de abril de 2026:
13.801 itens de 582 compras. As compras inteiras foram repartidas em treino (325), validação (131) e teste
(126) [m19].

**O alvo é a classe de material.** São 323 classes na base. No treino, 181 têm cinco itens ou mais. O PDM
tem 1.992 valores no treino e só 413 com cinco itens, pouco para medir. Serviço com código só traz o grupo.

**A base é mais fácil que o problema.** O item com código traz o texto do próprio catálogo: em 99% deles o
campo curto abre com o nome do PDM. Por isso o teste mede três formas do texto, e a última tira do texto
longo todas as palavras do nome do PDM, como substituto pessimista da descrição escrita à mão. Precisão e
cobertura nos 2.659 itens do teste:

| Texto | Só a consulta | Só a semelhança | As duas | Intervalo de 95% da precisão das duas |
|---|---|---|---|---|
| Nome curto | 99,5% em 90,7% | 99,8% em 90,4% | 99,5% em 91,6% | 99,1% a 99,9% |
| Texto longo | 99,8% em 91,1% | 99,6% em 84,1% | 99,8% em 95,6% | 99,45% a 100% |
| Sem o nome | nenhuma resposta | 94,1% em 43,0% | 95,1% em 54,6% | 93,15% a 96,7% |

O que isso diz:

- **Juntar as duas alcança mais itens sem perder precisão no texto de catálogo.** No texto longo, a semelhança
  classifica metade dos 237 itens que a consulta deixou, 119 certos em 120. Depois do corte de abril, a
  consulta dá classe a 92,9% dos 21.837 materiais sem código do Compras.gov.br, a semelhança a 80,5% e as duas
  a 95,8%.
- **Os limites tiveram de ser escolhidos de novo.** Com os da semelhança sozinha, a regra combinada ficava em 94,9%
  na validação sem o nome, abaixo dos 95% pedidos. Escolhidos para as duas juntas, ela fica em 95,1% na
  validação e no teste, muito perto do limite: o intervalo do teste começa abaixo dele.
- **Exigir que o nome termine evita erro onde o nome não está.** Sem essa exigência, o começo de uma
  característica passa por nome de material: seriam 38 respostas no teste sem o nome, todas erradas, contra
  nenhuma. No texto de catálogo a exigência quase não muda a precisão: dois erros a menos no nome curto e o
  mesmo número no texto longo.
- **Material novo sem o nome continua inseguro.** Quando o PDM também não estava no treino, a precisão sem o nome
  cai para 80,7% (166 inferidos em 719 itens).
- **Subir o limite compra precisão com cobertura.** Sem o nome, com margem de 0,10: 98,5% de precisão e 38,4%
  de cobertura com confiança de 0,65; 99,4% e 26,0% com 0,75.
- **Por classe, no texto longo:** das 100 classes com cinco itens ou mais no teste, 98 têm 95% ou mais dos dois
  lados: nos próprios itens inferidos e no que foi posto nelas. A tabela inteira e as trocas entre classes estão
  no resultado.

O teste foi lido pela primeira vez quando só havia a semelhança. A consulta foi desenhada depois, com o treino e a
validação, mas a ideia veio de um número do teste. Ele já não vale como teste nunca visto.

**O que falta medir é o texto livre.** Nos outros sistemas do PNCP, só 21 itens, de uma compra, têm classe
conhecida: a regra combinada inferiu 15 e acertou 14. Nos 275 materiais sem código desses sistemas ela dá classe a 24,4%, sem
que se saiba quantos estão certos. Há um sinal de que o risco é maior ali: em 6.300 itens que não são material,
9,0% receberiam uma classe, contra 3,5% com a semelhança sozinha e o limite antigo. `anotar` recusa serviço, mas o
número mostra o que o limite de 0,50 deixa passar em texto de fora.

Para medir, `python -m investigacao.m19_classificacao planilha` grava em `dados/`, fora do Git, um CSV com os 275
materiais sem código de outros sistemas, em ordem sorteada, e `avaliar` calcula precisão e cobertura do arquivo
preenchido. Antes de usar a inferência em compra municipal, essa conferência precisa ser feita.

**Informado e inferido não se misturam.** A inferência só entra em campos próprios (`classe_inferida`,
`confianca`, `margem`, `motivo`, `origem`, `metodo`, `nome_no_catalogo` e `versao_modelo`), e `metodo` diz qual dos dois
passos decidiu. Se a fonte trouxe código, PDM, grupo ou classe, nada é inferido. Nenhuma página do site usa a
inferência ainda.

## Preços de referência

`observatorio/referencias.py` lê os arquivos da ANP e da CMED e compara um preço de compra com eles. A medição 20
baixou os arquivos em 25/12/2026 e cruzou o conteúdo com as compras que já estavam no cache [m20]. A referência da ANP
entra nas páginas de combustível quando a geração recebe `--anp`. A da CMED não está em nenhuma página.

As duas referências respondem a perguntas diferentes, e nenhuma diz quanto a compra deveria ter custado: a da ANP é o
preço na bomba, e a da CMED é um limite legal de venda.

### Combustíveis (ANP)

- **O que é publicado.** Um CSV por mês e grupo de produtos desde janeiro de 2023, e um por semestre desde 2004,
  com um preço por posto, produto e dia. Gasolina comum e aditivada, etanol, diesel e diesel S10 em R$ por litro, GNV em R$
  por m³ e GLP em R$ por botijão de 13 kg. A pesquisa é semanal. O preço de compra do posto deixou de ser publicado em
  agosto de 2020: a referência é só de varejo.
- **O que os arquivos lidos têm.** 897.618 coletas de 13 meses, em 420 municípios de todas as UFs. Os nomes dos
  arquivos mensais seguem seis desenhos diferentes, então o endereço sai da página. O CNPJ do posto vem com pontuação
  num semestre e sem no outro, e "m³" também aparece como "m3".
- **"Número de postos pesquisados" é número de coletas.** Na planilha mensal por estado, essa coluna bate com o número
  de coletas nos 177 grupos de novembro de 2026, e em nenhum com o de postos distintos. Cada posto aparece 3,15
  vezes por mês, em média. Por isso o módulo conta as duas coisas e só usa como referência o grupo com cinco postos ou
  mais; 65 dos 1.997 têm menos.
- **A média oficial não é a média simples.** Mínimo e máximo são iguais aos daqui nos 177 grupos, mas a média só bate, até um
  centavo, em 32. A diferença vai de 5,9% a menos a 2,2% a mais. O módulo usa mediana e quartis das coletas,
  sem peso, e a metodologia do site diz isso.
- **Um arquivo termina com linhas vazias.** O do 1º semestre de 2025 tem, depois das coletas, 9.114 linhas só de separadores. A
  leitura pula a linha em que todos os campos estão vazios e recusa a que tem só alguns.

Quatro códigos do catálogo descrevem o produto que a ANP pesquisa: gasolina comum (461506), diesel S10 (461548), diesel
S500 (477915) e GLP doméstico (461652). Ficam de fora o diesel sem teor de enxofre na descrição, o de 50 mg/kg, a
gasolina aditivada de octanagem 91 e 95, a de aviação e o diesel marítimo. O código do GLP serve ao botijão de 13 kg
e ao de 45: só a unidade separa os dois.

Dos 1.000 registros de gasolina e diesel no cache, 344 têm um desses códigos e preço unitário confirmado; os
outros são de maior desconto, de critério não confirmado ou de outro produto. Com os meses baixados deu para comparar 207. A
mediana da razão entre a compra e a mediana da ANP, no mesmo mês e UF, é 0,996, e 92,8% ficam a até 20% de
distância. Três ficam fora do intervalo entre metade e dobro, com razões de 0,01 a 4.679: nelas, o preço registrado não
parece ser o de um litro. Os registros são a primeira página da API, não uma amostra, então isso mostra que a conta funciona, não quanto
o governo paga em relação à bomba.

No site, com `--anp`:

- **De onde vem.** `python -m observatorio.referencias baixar-anp` lê a página da ANP e traz quatro semestres de cada grupo de
  produtos e os meses que vieram depois. No pior caso são 27 pedidos, e o teto da fonte é 30. O resultado é um JSON com um
  resumo por mês, UF e produto, só dos grupos com cinco postos ou mais. Em 25/12/2026 deu 5.040 resumos de 29 meses, em 807 kB,
  e a geração com o cache comparou 320 dos 344 preços. Os outros 24 ficaram sem referência.
- **Onde aparece.** Num bloco de cada grupo de código e unidade, na página do material. A página é por PDM: os dois códigos de
  diesel dividem a mesma, cada um com o seu bloco. Unidade que não é litro, ou 13 kg no GLP, não é comparada, e o
  bloco diz isso. A razão mediana e os quartis só saem com cinco comparações ou mais.
- **O que não muda.** A comparação usa o preço da época dos dois lados, nunca o corrigido pelo IPCA. O CSV, o Parquet, a conciliação
  e as páginas dos órgãos são os mesmos com ou sem ela, e as compras de maior desconto ou de critério não confirmado continuam
  de fora.
- **No fluxo de publicação.** `incluir_anp` vem desligada. Ligada, a ANP é consultada depois do IPCA e antes do Compras.gov.br: se
  ela não responde ou um arquivo não segue o contrato, a rodada para ali.

### Medicamentos (CMED)

- **O que é publicado.** Duas listas em XLSX, ao governo (PMVG) e ao consumidor (PMC), de cerca de 13 MB cada, atualizadas todo mês
  segundo a página. A de 24/12/2026 tem 27.165 apresentações e 26 alíquotas de ICMS. O nome do arquivo leva data e hora.
- **A coluna PMVG não vale para todos.** Ela vem preenchida em todas as linhas, 20% abaixo do Preço Fábrica. O cabeçalho da
  própria lista diz que ela só se aplica aos medicamentos sujeitos ao CAP; nos outros, o limite de venda ao governo é
  o Preço Fábrica. São 20.340 apresentações, 75% da lista, em que ler a coluna direto daria um limite errado.
- **Preço liberado não tem limite.** São 2.609 apresentações.
- **A alíquota muda o limite em até 30%** e é a do estado de destino. A lista não diz qual é a de cada um, e marca 3.798
  apresentações como isentas por convênio. Quem compara precisa informar a alíquota.
- **O preço é da embalagem.** Em 17.772 apresentações, 65%, dá para ler sem dúvida quantos comprimidos, cápsulas ou
  drágeas ela tem. Nas outras, só a embalagem inteira se compara.
- **Edições antigas.** A página oferece as de 2021 em diante. As de 2021 a 2024, e parte das de 2025, são `.xls` binário
  ou PDF, que a biblioteca padrão não lê.

**Não há comparação segura com as compras hoje**, por três motivos medidos:

1. O Compras.gov.br não informa EAN, registro nem código GGREM. Sobra o texto. Dos 1.591 materiais ativos da classe de
   medicamentos, 835 têm o nome de uma substância da lista.
2. O texto não chega à apresentação. Dos 591 códigos no cache, 297 têm alguma apresentação com a mesma substância e
   concentração, e só 42 têm uma única. O código típico cabe em dez, e o maior limite por unidade é 2,8 vezes o menor
   (mediana de 151 códigos).
3. A lista vale da publicação em diante. Nenhum dos 536 registros de medicamento do cache é posterior a 24/12/2026.

Um caminho possível é casar à mão os medicamentos mais comprados, código por código, e usar para cada compra a edição da
lista que valia no dia. Em XLSX, a página tem as de parte de 2025 em diante.

### SINAPI e FIPE

As duas foram tentadas de novo em 25/12/2026, só com GET e HTTPS [m22]. Nenhuma serve de referência para um preço de compra.

**SINAPI pelo IBGE: responde, mas é outra coisa.** A API de agregados, a mesma do IPCA, tem nove tabelas do SINAPI, sem chave. Três
seguem até novembro de 2026, e todas dão o custo do metro quadrado de uma obra:

- O custo médio por UF vai de R$ 1.784,85 em Sergipe a R$ 2.352,61 no Acre. No Brasil são R$ 2.010,15, dos quais R$ 1.135,50 de material e
  R$ 874,65 de mão de obra. Em reais, a série começa em setembro de 2012. Outra tabela separa o custo por tipo de projeto e padrão de
  acabamento.
- A tabela que tinha preço de material, com 69 materiais e serviços por UF, parou em setembro de 2013.
- Não dá para cruzar com os códigos de material. Os 855 registros de material de construção do cache são cimento, argamassa e acabamento,
  em saco, quilo, unidade ou metro cúbico. Nenhum é metro quadrado de obra.
- Como índice de correção, no lugar do IPCA, mudaria pouco. De novembro de 2019 a novembro de 2026 o material subiu 87,3%, e o IPCA, 47,0%.
  Só que a diferença vem dos dois primeiros anos: de novembro de 2021 em diante foram 25,7% e 27,3%. Das 700 compras comparáveis, só 25
  teriam o preço corrigido mais de 5% diferente.
- A resposta com a série inteira vem com a unidade vazia; ela só aparece no pedido de um mês. A leitura está na medição, com o formato
  conferido, e não virou módulo.
- A licença não foi confirmada. A página de documentação da API recusou o cliente (403, três tentativas), e não houve insistência.

**SINAPI pela Caixa: continua fechado.** A página do SINAPI, um arquivo mensal e até o `robots.txt` respondem 302 para o próprio endereço,
sem conteúdo. É lá que estão os preços de insumo por UF. O endereço do arquivo é o que a Caixa costuma usar, e não foi confirmado.

**FIPE: não há rota aberta.** O endereço antigo continua mandando para HTTP. `https://veiculos.fipe.org.br/` já responde, mas:

- a consulta é por POST, e o mesmo endereço devolve 404 a um GET. O coletor só faz pedidos de leitura, e o POST não foi tentado;
- a página carrega um reCAPTCHA, diz "todos os direitos reservados" e não cita licença aberta;
- ela oferece a tabela completa por contrato, pedido por e-mail.

## Serviços

O Compras.gov.br tem uma consulta de preços de serviços, com o catálogo CATSER. A medição 22 leu o catálogo inteiro e a primeira página de
preços de 25 códigos, com 39 pedidos [m22]. **Serviço continua fora do site**: quase nenhum preço se compara com outro do mesmo código.

- **A unidade quase nunca diz o que foi comprado.** Dos 3.114 serviços do catálogo, 2.691 (86%) só aceitam "UNIDADE", que serve tanto para
  uma visita quanto para o contrato do ano. Só 304 (10%) aceitam alguma unidade que mede: área, massa, hora, quilômetro. Na amostra
  da medição 3, 89% dos 7.142 itens de serviço estão em UNIDADE.
- **Quantidade 1 costuma ser o contrato inteiro.** São 40% dos itens de serviço da amostra, contra 7% dos de material. Em dez grupos com
  unidade que mede deu para comparar as medianas. Em nove, a dos registros com quantidade 1 é de 14 a 318.750 vezes a dos outros.
- **Sobra pouco.** Dos 11.870 registros lidos, 64% têm critério de preço unitário confirmado, 31% têm critério não confirmado e 5% são de
  maior desconto. Sem os que não têm unidade que mede e os de quantidade 1, ficam 1.548, 13%.
- **O que sobra varia demais.** A régua são os materiais que o site já mostra: três quartos dos 77 grupos com 20 preços e dez compras têm o
  terceiro quartil a até 3,12 vezes o primeiro, e a até 2,46 vezes quando cada compra conta uma vez só. Na mesma regra passam 52 deles, 68%.
  Dos 16 grupos de serviço em unidade que mede, passam três.
- **Os três são de um código só**, aluguel de veículo com motorista, por dia, por hora e por quilômetro. O nome do código junta veículo leve
  e pesado, e os registros são de setembro a dezembro de 2026. A regra diz que os preços variam pouco, não que o serviço é o mesmo.
- **Ignorar a unidade não ajuda.** Dos 35 grupos em UNIDADE, posto, mês ou sem unidade, nenhum passaria.
- **Quase.** Coleta de lixo hospitalar por quilo cumpre a régua entre os preços (2,49) e perde por pouco entre as compras (2,73). A de lixo
  comum, por quilo, fica em 3,14 e 3,26.

A regra foi escrita depois de ver 20 códigos, e outros cinco, sorteados, só foram lidos depois. Nenhum deles teve grupo comparável. Um trouxe
um critério que os materiais não têm, o 4, que no módulo de contratações se chama "Técnica e preço". Ele fica fora da comparação, e qualquer
outro valor novo para a leitura. O contrato dos materiais não mudou: se o 4 aparecer lá, a coleta para, como antes.

**Em alguns códigos, quase todo fornecedor é pessoa física.** Com os de empresário individual, são 8% dos registros lidos, contra 4% nos
materiais. Quase metade vem de um código só: no transporte de água em carro-pipa, 443 dos 500 registros são de CPF. Em três registros, o objeto
da compra traz um número no formato de CPF, e em um, a descrição. Por isso `observatorio/servicos.py`, que tem o contrato e a regra, não
devolve fornecedor nem texto livre, e a série que ele grava só pode ficar em `dados/`.

Se serviço voltar ao escopo, o caminho é código a código: ler a primeira página, aplicar a regra e olhar os registros antes de publicar. Para
ler inteiros só esses 25 códigos seriam 502 páginas, com 242.788 registros.

## Páginas de fornecedor

`observatorio/perfil_fornecedor.py` monta a página de cada pessoa jurídica que aparece com nome, só com as linhas que o mascaramento
já liberou. Com o cache e o cadastro de 2026-11, são 1.383 CNPJs, em 4.012 dos 15.005 registros. Mais da metade deles tem um registro só.

- **Quem entra.** A regra é a do mascaramento, sem nenhuma nova. Uma linha de pessoa jurídica sem CNPJ válido ou sem razão social para a
  geração, porque seria um erro de tratamento. O CNPJ completo é a chave, então cada filial tem a sua página.
- **Quem não está na lista.** O índice traz os registros e os fornecedores distintos de cada classe sem nome. A pessoa jurídica com nome é
  27% dos registros, e o CNPJ de uma pessoa, 62%. Nas classes mantidas de uma versão anterior, quem está sem nome não tem
  identificador, e o número de fornecedores sai como desconhecido.
- **O que a página compara.** A mediana do fornecedor e a de todos, no mesmo código e na mesma unidade. A de todos é a da página do
  material, com os preços do próprio fornecedor, para o mesmo número não aparecer diferente em dois lugares. Se ele é o único do
  grupo, a tabela diz. Sem unidade, a de todos não aparece, como na comparação entre órgãos. Na embalagem sem a capacidade ou
  sem a medida, não aparece nenhuma das duas, porque o preço fica fora das estatísticas.
- **O que a página não faz.** Não há razão entre as medianas, posição, nota nem soma de preço vezes quantidade: um engano de unidade num
  registro só mudaria o total. As listas seguem o alfabeto. Sanções e concentração ficam fora até as decisões pendentes da seção
  seguinte.
- **Tamanho.** As páginas e os arquivos de dados que iam ao lado delas somavam 14 MB, cerca de 10 kB por fornecedor. O índice
  tem 370 kB, porque a lista inteira está na página, para funcionar sem script. Com dezenas de milhares de fornecedores ela vai precisar ser dividida.
- **O que não mudou.** O Parquet, o CSV, a conciliação e os anexos de versão são os mesmos com ou sem as páginas.
- **Fora dos buscadores.** Decisão de 25/12/2026: as páginas individuais (`fornecedor/<cnpj>.html`) levam `<meta name="robots" content="noindex">`,
  porque a razão social de uma limitada pode ter o sobrenome dos sócios. Em 29/12/2026 o mesmo `noindex` foi estendido para a lista
  `fornecedores.html`, que traz as mesmas razões sociais e CNPJs, sem criar `robots.txt` com `Disallow` (que impediria os rastreadores
  de ler o `noindex`). As outras páginas do site continuam indexáveis, e nas de
  material e de órgão quem vendeu aparece só pelo CNPJ, com o link para a página dele: até 29/12/2026 a razão social estava escrita nelas,
  e o `noindex` tirava dos buscadores o perfil, não o nome. A marca que repete a razão social inteira de quem vendeu (42 de 14.429 registros com
  marca no cache) vira "nome do fornecedor" nessas páginas. O limite: o CSV, o JSON e o Parquet continuam com a razão social, e num site
  de projeto do GitHub Pages não há como pedir aos buscadores que não os leiam.
- **Material com muitas combinações de código e unidade.** Medido em 29/12/2026 com a coleta inteira de PNEU VEÍCULO AUTOMOTIVO (31.462 registros,
  380 combinações): com o detalhe de todas, a página tinha 7,0 MB, ou 723 KB com gzip. Acima de 20 combinações (`site.DETALHES_NA_PAGINA`),
  a página do material detalha só as 20 com mais registros, e cada combinação ganha a própria (`material/<pdm>-<âncora>.html`). Com a
  divisão, a página principal (`material/<pdm>.html`) caiu para 0,9 MB, ou 132 KB com gzip. As âncoras continuam na página do
  material, para os links das páginas de órgão e de fornecedor.

## Avisos de novos dados

`observatorio/novidades.py` registra o que mudou em cada publicação, em `dados/novidades.json`, e o site monta o `feed.xml` com a mesma
lista, em Atom 1.0. É a parte de avisos da fase 5, sem servidor, banco nem serviço de fora.

- **O que cada entrada tem.** Classes novas, atualizadas, mantidas e que saíram; registros e materiais do acervo e a diferença para a
  versão anterior, no total e por classe atualizada; o mês do cadastro do CNPJ; e o mês do IPCA e o período da ANP, se foram usados.
- **De onde vem o histórico.** O arquivo é mais um anexo da versão, conferido como os outros. As diferenças são calculadas com os
  Parquet da versão anterior, então uma versão de antes do histórico também serve de base. São no máximo 50 entradas.
- **Identificador e data.** O identificador é a data da coleta mais o começo do SHA-256 da entrada, refeito a cada leitura: uma entrada
  mexida é recusada. A data é a do fim da coleta, porque nenhum arquivo do site traz a hora em que foi gerado.
- **Privacidade.** Nenhuma entrada fala de fornecedor. O pedido de retirada não aparece, porque dizer que houve um ajudaria a achar quem
  foi. A varredura lê o `feed.xml` por dentro: sem o escape do XML e, no conteúdo em HTML, sem o segundo escape.
- **Endereço do site.** Com `--url-base`, ou a variável `URL_BASE` no fluxo, os links do feed são absolutos. Sem ele, são relativos, e
  os identificadores usam o esquema `tag:` (RFC 4151).
- **Buscadores.** O mesmo endereço forma o `sitemap.xml`, o endereço oficial e a prévia de link das páginas que não pedem `noindex`. A
  lista sai das próprias páginas prontas, então uma que passe a pedir `noindex` sai do mapa sozinha. As descrições são lidas pela varredura
  como qualquer outro atributo.

## Sanções a fornecedores

`observatorio/sancoes.py` lê o CEIS e o CNEP e cruza as sanções com as compras. A medição 21 baixou os arquivos de 24/12/2026 e
usou os registros e o cadastro que já estavam em disco [m21]. Nenhuma página do site usa isso ainda.

### O que os arquivos têm

- **Acesso.** Um zip por cadastro e por dia, sem chave. A página do Portal da Transparência diz a data, e o download redireciona para o
  servidor da CGU. O CEIS abre em 33 MB, e o CNEP, em 2 MB. São CSV com ponto e vírgula, em codificação de um byte por
  letra, e não em UTF-8. O cabeçalho escreve "ABRAGÊNCIA".
- **Licença não confirmada.** A página de download não declara nenhuma. As dos termos de uso e do dicionário de dados recusaram o
  cliente (resposta 405), e não houve nova tentativa. É preciso ler os termos no navegador antes de publicar algo daqui.
- **Pessoa física sem máscara.** Das 23.546 linhas do CEIS, 8.945 trazem CPF e nome. No CNEP são 34 de 1.898. Também há 519 linhas de
  firma individual entre os CNPJs, com a raiz ou o CPF na razão social, e algo no formato de CPF no número do processo ou nas
  observações. A leitura descarta as linhas de pessoa e não guarda nome, processo nem observação de ninguém. Sobram 15.929 sanções a CNPJ.
- **É uma fotografia, não um histórico.** No CEIS, só 521 das 12.793 sanções a CNPJ com data final já tinham terminado, 4%. No
  cruzamento, há 362 pares de compra e sanção em que a sanção veio depois da compra e um em que ela já tinha acabado. O que terminou sai do
  arquivo. Para dizer o que valia na data de uma compra antiga seria preciso guardar os arquivos dia a dia.
- **Data final.** Falta em 12% das sanções do CEIS e em 98% das do CNEP, que são quase todas multa ou publicação da decisão. Há 642
  no CEIS "com prazo determinado" e sem a data, e 314 "sem prazo determinado" com ela. O tipo não substitui a data.
- **Abrangência.** "Sem Informação" em 17% do CEIS e em 24% do CNEP. Um CNPJ tem 68 sanções, e 22 linhas do CEIS repetem outra com
  código diferente: contar linhas não é contar empresas.

### O cruzamento

Só foram procurados os 1.383 fornecedores que o site exibe com nome, em 4.012 dos 15.005 registros. Os outros 73% dos registros são contados e
mais nada: dizer que um fornecedor sem nome tem sanção ajudaria a achar quem é.

| Situação na data da compra | Registros | Fornecedores |
|---|---|---|
| Vigente | 24 | 11 |
| Já tinha começado, sem data final na fonte | 10 | 2 |
| Só começou depois | 234 | 60 |
| Já tinha terminado | 1 | 1 |

Um registro pode estar em mais de uma linha. Ao todo, 68 fornecedores, 4,9%, têm alguma sanção. Vigente não quer dizer que valia para aquela compra: em 19 dos 30
pares, a abrangência se limita à esfera ou ao órgão que sancionou, e quem comprou é de outra esfera. O módulo mostra a
abrangência e não conclui nada.

O casamento é pelo CNPJ completo. Outros 7 fornecedores, em 34 registros, só têm sanção em outra filial da mesma empresa. A sanção é aplicada à
empresa, então essa regra precisa de decisão antes de ir para o site.

### Concentração e mascaramento

O mascaramento tira o nome de 73% dos registros, e a pergunta é se dá para mostrar a fatia do maior fornecedor. A medição usou os 80 grupos de
código e unidade com 20 preços ou mais e comparou o que se vê com o que é, contado na memória com todos [m21]:

- **Contar só quem tem nome engana.** A fatia do maior visível sobre os visíveis tem mediana de 25%; a do maior fornecedor de verdade, 9%.
  Em 45 de 79 grupos o erro passa de 10 pontos. Por valor é pior: 52% contra 27%, com erro acima de 10 pontos em 62.
- **O maior costuma ser alguém sem nome:** em 51 dos 80 grupos.
- **A faixa possível é larga.** Só com o total de registros sem nome, a fatia do maior pode estar em qualquer ponto de uma faixa com
  74 pontos de largura (mediana). Com a contagem de fornecedores distintos por classe, que o site já publica, ela cai para 17, e
  em 30 dos 80 grupos fica em até 10. Só em 8 dá para garantir que o maior visível é o maior de todos.

Por isso, a fatia calculada só com os visíveis não deve ir para o site. Há duas saídas: mostrar a faixa, com a explicação, ou
publicar a fatia de verdade do maior sem dizer quem é. A segunda é mais clara, mas pede uma decisão de privacidade, porque num grupo
pequeno o número pode apontar alguém. E só dá para calcular nas classes coletadas na rodada: as mantidas de uma versão
anterior já chegam sem o identificador de quem não tem nome.

## Tribunais de contas e Querido Diário

A medição 23 leu, em 25/12/2026, o que os tribunais de São Paulo, do Rio Grande do Sul e da União publicam e o que o Querido Diário responde.
Foram 37 pedidos, só com GET e HTTPS, 17 deles até achar os endereços [m23]. **Só o TCE-RS tem preço unitário de compra.**

### TCE-RS: preço unitário de compras municipais

O portal publica as licitações do LicitaCon num zip por ano e por órgão, sem chave, e atualiza os dois últimos anos todo dia. O de 2026 tem
305 MB, levou 20 minutos para baixar e traz 158.249 licitações de 1.145 órgãos, 137.873 delas de prefeituras.

- **O preço é unitário de verdade.** O manual do leiaute define o campo como o valor unitário do item na proposta vencedora. Preço vezes
  quantidade dá o total em todos os itens conferidos. A gasolina comum fica em 0,977 da mediana da bomba que a ANP mede no estado no mesmo mês, e
  99% das 112 compras comparadas ficam a até 20% dela. O preço é o da proposta, não o de uma nota fiscal, e quem declara é o órgão.
- **O que `observatorio/licitacon.py` aproveita.** De 1.304.734 itens, 376.390 são compras com preço homologado, adjudicação no nível do
  julgamento e vencedor com CNPJ, de 658 órgãos. Saem 548.699 de serviços, obras e outros objetos, 233.302 de dispensa, inexigibilidade e adesão
  a ata, que não têm valor homologado, 144.639 sem preço e 930 sem adjudicação no nível do julgamento. Cada um que fica tem o link do registro
  original.
- **Falta o código.** O item só tem o texto que cada órgão escreveu. Juntando texto e unidade iguais, 81 grupos têm 20 preços de dez
  licitações, e 79 passam na regra de variação da seção "Serviços", na qual passam 68% dos materiais. São cenoura, gasolina, areia. Só que eles
  somam 2.503 preços, 0,7% do total. Com as mesmas palavras em qualquer ordem são 10.544, 2,8%, e passam 75% dos grupos.
- **A classe inferida ajuda pouco.** O modelo da fase 3 dá uma classe a 26% de 20.000 descrições sorteadas. O acerto dele aqui não foi medido, e
  classe não basta para comparar preço.
- **Privacidade.** O zip traz 598.124 linhas de pessoa com CPF aberto, quase todas sem nome. O leitor não abre essa tabela, descarta o item com
  vencedor que não é CNPJ, não devolve documento nenhum e só aceita o zip em `dados/` ou fora de um repositório.
- **Licença não declarada.** O campo está vazio nos 100 conjuntos lidos do catálogo. O portal descreve dado aberto como dado de uso livre, em
  termos gerais.
- **Repetição com outras fontes.** 48% das licitações dizem ter sido publicadas no PNCP, e o arquivo não traz a chave de lá. Juntar as duas
  fontes contaria compra em dobro.

Nada disso está no site. O caminho para usar é a correspondência de itens da fase 3, começando por alimentos, combustível e material de obra, em
que o texto já se repete.

### TCE-SP: despesa e licitação sem preço unitário pago

- **API de despesas.** Um mês de quatro municípios deu 21.036 linhas de empenho, liquidação e pagamento por credor. Não há item, quantidade nem
  preço. Pessoa física são 16% das linhas, com o nome inteiro e seis algarismos do CPF.
- **Arquivo de licitações.** Traz item, quantidade, unidade e preço unitário **orçado**, e o valor da proposta de cada participante. O valor da
  proposta vencedora fica perto do unitário orçado em 18% das linhas, perto do total em 5% e longe dos dois em 77%: não dá para saber a que
  ele se refere. Dezembro de 2025 são 3,7 milhões de linhas para 239 mil itens, porque cada item se repete por participante.
- **Arquivo de contratos.** Só o valor total do contrato.
- **Uso possível.** Contexto e auditoria, não comparação de preço. As páginas lidas não citam licença, e nenhum arquivo traz a chave do PNCP.

### TCU: as listas de sanção só por POST

O endereço novo dos dados abertos é `sites.tcu.gov.br/dados-abertos`. As listas de inabilitados e de licitantes inidôneos são consultadas por
POST, segundo a documentação do próprio tribunal; um GET devolve 405. O projeto só faz pedido de leitura, e o POST não foi feito. As listas
trazem CPF. Os termos do portal reservam os direitos, permitem republicar citando a fonte e proíbem uso comercial.

O CEIS de 24/12/2026 já tem 136 sanções do TCU, 115 delas de inidoneidade a pessoa jurídica. Quanto falta nele em relação à lista do tribunal não
foi medido. Os acórdãos saem por GET, em JSON, mas são texto, sem preço.

### Querido Diário: texto de diário, não dado de compra

A API mudou para `api.queridodiario.org.br` e responde sem chave, com conteúdo sob CC-BY 4.0. Cobre 510 municípios, 9% do país. Devolve trechos
e o PDF do diário, sem campo de item, valor ou fornecedor: tirar preço dali seria interpretar texto livre. As duas buscas levaram 22 e 80
segundos. Pode servir para achar a publicação de uma compra, não para comparar preço.

## Banco de Preços em Saúde

O BPS é o sistema em que estados e municípios registram o que compram de medicamentos e dispositivos médicos. A medição 24 leu, em 25/12/2026,
todos os registros de 2020 a 2026, com 23 pedidos, só GET e HTTPS [m24]. **É a primeira fonte do projeto que junta preço municipal de fora do
Compras.gov.br, código de catálogo e unidade estruturada**, mas ainda não dá para pôr no site.

### De onde vêm os arquivos

- **A página do gov.br está desatualizada.** Ela lista 27 bases, desde 1997, e a mais nova é a de 2023 e 2024, publicada em 24/02/2025. A página
  promete CSV, mas as duas bases mais novas são planilhas XLSX, e 52% das linhas de 2024 são repetição.
- **O portal de dados abertos do SUS tem o que falta.** A página de dados abertos do ministério leva a ele; a das bases, não. São sete CSV, de 2020 a
  2026, com 32 MB em zip. Os lidos foram refeitos no próprio dia, embora o portal declare atualização semestral. De 89% a 97% das linhas distintas das
  planilhas, conforme o ano, estão neles.
- **Os arquivos ficam num servidor compartilhado.** O endereço que o portal publica é o de um serviço de armazenamento com muitos donos. O
  catálogo de fontes aceita nele só a pasta do BPS, e a coleta recusa o resto.
- **Licença.** O campo do conjunto está vazio, e o rodapé do portal e o do gov.br dizem Creative Commons Atribuição-SemDerivações 3.0. Dado tratado
  pode contar como obra derivada: é preciso perguntar ao ministério antes de publicar.

### O que os registros têm

- **Contrato estável.** Os 437.913 registros têm as mesmas 34 colunas, e em todos os aceitos preço vezes quantidade dá o total.
  `observatorio/bps.py` aceita 430.077: saem 7.716 compras judiciais, 45 de instituição privada e 75 sem unidade.
- **Cobertura.** São 93% de municípios, 7% de estados e 122 registros federais. Os municípios caem de 459 em 2020 para 392 em 2022, 226 em 2025 e 153
  em 2026. De 2022 para 2023, os registros caem de 93.853 para 39.734; um informe do ministério diz que o sistema mudou de versão e que os dados de
  2023 e 2024 ainda estavam sendo inseridos. Rondônia sozinha tem 24% dos registros de 2026.
- **Atraso.** Entre a compra e o registro passam de 70 a 294 dias, na mediana de cada ano. Até as compras de 2020 ainda recebiam registros em dezembro
  de 2026.
- **Código de catálogo.** Todos os registros têm um código de seis algarismos, e em 99,9% o padrão descritivo existe no catálogo do Compras.gov.br. São
  15.012 materiais. O cache já tinha 1.554 deles, que somam 45% dos registros.
- **Uma armadilha na unidade.** A capacidade vem em centésimos: 100 numa ampola de 1 ml. O leitor corrige e confere com a unidade por extenso.

### O que dá para comparar

- **Os preços variam pouco.** Em 2025 e 2026, 728 grupos de código e unidade têm 20 preços de dez compras, e 675 (93%) passam na regra de variação da
  seção "Serviços", na qual passam 68% dos materiais do Compras.gov.br. Eles somam 62% dos preços aceitos desses dois anos.
- **A ponte com a CMED existe.** Dos registros aceitos de 2026, 52% trazem o registro da Anvisa, e 99% desses estão na lista de 24/12/2026. Em 2020 são
  75%. Em 97% dos casos de 2026 o nome da substância também bate. É o que falta no Compras.gov.br, que não diz qual apresentação foi comprada.
- **Preço contra o limite.** Em 6.527 registros dá para comparar por comprimido, cápsula ou drágea. A mediana é 0,26 do limite com ICMS zero e 0,20 com a
  maior alíquota, e a razão passa de 1 em 13% e em 5%. Isso não diz que a compra ficou acima do teto: a lista é posterior a quase todas elas, e a
  alíquota do comprador não é conhecida. Em 103 registros a razão é de dez vezes ou mais mesmo na maior alíquota, e a causa pode ser preço de
  caixa lançado como o de um comprimido.
- **Medianas parecidas com as do Compras.gov.br.** Só cinco grupos têm cinco preços ou mais de cada lado desde 2024. A mediana do BPS fica entre 0,93 e
  1,14 da outra. As duas fontes têm o mesmo defeito: no tubete de anestésico de 1,8 ml, a mediana passa de R$ 100 nas duas, e o primeiro
  quartil fica perto de R$ 3. São preços de caixa e de tubete na mesma unidade.

### O que impede o uso no site

1. **Não há link para o registro original**, nem chave do PNCP ou do Compras.gov.br. O projeto só mostra compra com link.
2. **Compra em dobro.** Dos 159 compradores de 2026, 72 têm o CNPJ de um órgão cadastrado no Compras.gov.br, e deles vêm 43% dos registros (52% em 2020).
   Em 25 registros do cache, o mesmo comprador tem o mesmo código no BPS, e em três deles há lá também o mesmo fornecedor e o mesmo preço. É pouco
   para estimar a parcela, mas mostra que a repetição existe. Sem chave, as saídas são mostrar as fontes separadas ou tirar esses compradores.
3. **Licença**, como dito acima.

### Privacidade

- **O paciente aparece no texto livre.** A observação cita paciente, autor ou beneficiário em 720 das 7.716 compras judiciais e em 435 das outras. Em
  39 registros vêm as iniciais logo depois. Nomes não foram procurados, mas podem existir. Ao lado do medicamento e do município, é dado de
  saúde. O leitor não lê esse campo e deixa de fora toda compra judicial.
- **Fornecedor.** Todos têm CNPJ válido. Quatro registros trazem número no formato de CPF na razão social do fornecedor, e 373, na do fabricante. O
  leitor não devolve nenhum dos dois.
- **Arquivo.** O zip só é lido em `dados/` ou fora de um repositório, e a medição para se algum nome ou documento for parar no resultado.

## Outras fontes

Acesso testado com uma requisição por endereço, sem conta e sem chave [m10]. Licença e
frequência conforme a página de cada fonte.

| Fonte | Para quê | Acesso em 13/11/2026 | Observação |
|---|---|---|---|
| IPCA, IBGE (`servicodados.ibge.gov.br`) | Corrigir preços pela inflação | API respondeu com o índice de outubro de 2026 | Mensal. A série inteira vem num pedido: 564 meses até novembro de 2026, publicado 11 dias depois do fim do mês [m18]. O [ensaio 51683685079](https://github.com/MatheusCavalcanteF/observatorio-compras-publicas/actions/runs/51683685079) baixou a série de dentro do GitHub Actions. Ficha no `dados.gov.br` conferida em 29/12/2026: `Other (Public Domain)` |
| [ANP, série de preços de combustíveis](https://www.gov.br/anp/pt-br/assuntos/precos-e-defesa-da-concorrencia/precos/precos-revenda-e-de-distribuicao-combustiveis/serie-historica-do-levantamento-de-precos) | Referência para gasolina, diesel, etanol e gás | Página respondeu, com planilhas semanais e mensais por município | Arquivos por posto baixados em 25/12/2026 [m20]. Em 29/12/2026, a ficha oficial no `dados.gov.br` declarava `Creative Commons Attribution`, enquanto o rodapé geral do `gov.br` traz `CC BY-ND 3.0`; `incluir_anp` segue `false` por padrão |
| [CMED, Anvisa](https://www.gov.br/anvisa/pt-br/assuntos/medicamentos/cmed/precos) | Preço máximo de medicamentos | Página respondeu; lista de 09/11/2026 em planilha | Teto regulado, não preço de mercado. Lista de 24/12/2026 baixada em 25/12/2026 [m20] |
| [Banco de Preços em Saúde](https://www.gov.br/saude/pt-br/acesso-a-informacao/banco-de-precos/bases-anuais-compiladas) | Preços de saúde | Página respondeu | Avaliado em 25/12/2026: preço unitário com código CATMAT e registro da Anvisa, em CSV diário no portal de dados abertos do SUS; sem link do registro; CC BY-ND 3.0 [m24] |
| CEIS e CNEP, Portal da Transparência | Sanções a fornecedores | Páginas de download responderam, com arquivo do dia | A API exige chave gratuita com cadastro (resposta 401 sem ela). Os arquivos do dia não exigem: os de 24/12/2026 foram baixados em 25/12/2026 [m21] |
| TCE-SP (`transparencia.tce.sp.gov.br`) | Despesas municipais de São Paulo | API respondeu com 644 municípios | Avaliado em 25/12/2026: despesa por credor e licitação com preço orçado, sem preço unitário pago; sem licença nas páginas lidas [m23] |
| TCE-RS (`dados.tce.rs.gov.br`) | Dados municipais do Rio Grande do Sul | Portal respondeu | Avaliado em 25/12/2026: preço unitário homologado por item, sem código de catálogo; licença não declarada [m23] |
| CNPJ, Receita Federal (`arquivos.receitafederal.gov.br`) | Natureza jurídica e situação do fornecedor | A página inicial respondeu; o caminho antigo dos arquivos devolveu 404 | Endereço novo localizado em 26/11/2026 [m14]; arquivos de 2026-11 baixados e leiaute conferido em 28/11/2026 (seção 6) [m15]. Ficha no `dados.gov.br` conferida em 29/12/2026: `Creative Commons Attribution`, sem redistribuição do cadastro bruto |
| SINAPI, Caixa | Referência de custos de construção | Redirecionamento em círculo | Igual em 25/12/2026, até no `robots.txt`: não acessível por programa [m22] |
| SINAPI, IBGE (`servicodados.ibge.gov.br`) | Custo da construção por UF | Não testado nesta data | Respondeu em 25/12/2026. É custo por m² de obra, não preço de material; licença não confirmada [m22] |
| FIPE | Referência de preço de veículos | Redireciona para endereço sem HTTPS, recusado pelo cliente | Avaliada em 25/12/2026: a consulta é por POST, não há licença aberta, e a tabela completa é por contrato [m22] |
| TCU, dados abertos | Fiscalizações | 404 no endereço testado | Avaliado em 25/12/2026 no endereço novo: listas de sanção só por POST, acórdãos por GET; parte das sanções já está no CEIS [m23] |
| Querido Diário | Diários oficiais municipais | Sem resposta no endereço da API | Avaliado em 25/12/2026 no endereço novo: texto de diários de 510 municípios, CC-BY 4.0, sem dado estruturado de compra [m23] |

Todas as linhas já foram avaliadas.

### Licenças das fontes da primeira versão (conferidas em 29/12/2026)

As fichas oficiais no Portal Brasileiro de Dados Abertos (`dados.gov.br`) foram conferidas em
29/12/2026 e passaram a constar em `metodologia.html#licencas`, exibindo apenas as fontes
efetivamente usadas em cada geração:

- **Compras.gov.br (MGI / SEGES):** `Creative Commons Attribution` ([ficha no dados.gov.br](https://dados.gov.br/dados/conjuntos-dados/compras-publicas-do-governo-federal)).
- **Cadastro do CNPJ (Receita Federal):** `Creative Commons Attribution` ([ficha no dados.gov.br](https://dados.gov.br/dados/conjuntos-dados/cadastro-nacional-da-pessoa-juridica---cnpj)); o cadastro bruto não é redistribuído, entra apenas para classificar e mascarar fornecedores.
- **IPCA (IBGE, tabela 1737, variável 2266):** `Other (Public Domain)` no conjunto "Índice Nacional de Preços ao Consumidor Amplo - IPCA" ([catálogo oficial do IBGE no dados.gov.br](https://dados.gov.br/dados/organizacoes/visualizar/instituto-brasileiro-de-geografia-e-estatistica-ibge)); os valores corrigidos pela inflação são transformações calculadas por este projeto sobre o número-índice oficial.
- **Série Histórica de Preços de Combustíveis e de GLP (ANP):** `Creative Commons Attribution` na [ficha do dados.gov.br](https://dados.gov.br/dados/conjuntos-dados/serie-historica-de-precos-de-combustiveis-e-de-glp), enquanto o rodapé geral do `gov.br` traz `CC BY-ND 3.0`; por isso `incluir_anp` continua `false` por padrão e a fonte só entra em `metodologia.html#licencas` quando ativada.

O portal `dados.gov.br` declara `Creative Commons Attribution` sem explicitar a versão (`3.0` ou `4.0`).

## Arquitetura

Site estático, sem servidor, sem banco hospedado e sem serviço pago.

```
fontes oficiais ──> coleta (agendada, com cache) ──> dados brutos, fora do repositório
                                                         │
                          tratamento: chave, unidade, mascaramento, estatística
                                                         │
                 ┌───────────────────────────────────────┴───────────────────┐
        arquivos de dados (Parquet por classe e ano)          páginas e JSON por PDM
                 └──────────────────── site estático ────────────────────────┘
```

- **Coleta.** Roda agendada, na minha máquina ou em fluxo de automação do repositório
  público, com teto de requisições, intervalo entre chamadas, cache e parada em bloqueio (o
  cliente de `investigacao/coleta.py` já faz isso). Só fala com os domínios do catálogo de
  fontes. A carga inicial da pesquisa de preços é estimada em 25,6 mil requisições [m06]; a
  um segundo de intervalo, cabe em menos de um dia de máquina, dividida em lotes.
- **Tratamento.** Uma linha por `idCompraItem`; unidade montada com sigla, capacidade e
  medida; fornecedor mascarado antes de qualquer arquivo publicável existir.
- **Publicação.** Cada número mostra fonte, período e data da coleta. O site mostra a data
  da última coleta que deu certo.

### Esquema de dados da primeira versão

| Campo | Origem | Observação |
|---|---|---|
| `registro` | `idItemCompra` | Chave única do registro na pesquisa de preços (`idCompraItem` se repete quando o item tem mais de um fornecedor) |
| `item` | `idCompraItem` | Identificador do item de compra; termina em `*` quando o número do item passa de 99.999 |
| `compra` | os 17 primeiros dígitos de `idCompraItem` | O campo `idCompra` vem como número e perde o zero à esquerda quando a UASG começa com zero (070014 vira 70014) [m13] |
| `codigo`, `pdm`, `classe` | catálogo de materiais | Informados pelo órgão. Código inferido, quando existir, fica em coluna separada |
| `data` | `dataCompra` | |
| `preco`, `quantidade` | `precoUnitario`, `quantidade` | |
| `unidade` | sigla, capacidade e medida | Preços de unidades diferentes nunca se misturam. A embalagem com medida e sem capacidade ("EMB KG"), ou com capacidade e sem medida ("CX 50"), fica fora das estatísticas |
| `uf`, `municipio`, `uasg`, `orgao`, `esfera`, `poder` | registro e cadastro de unidades | |
| `marca` | `marca` | Texto livre, sempre escapado |
| `unidade_a_conferir` | verificação de unidade | Marca do preço que parece de embalagem ou de lote. O preço continua nas estatísticas |
| `criterio` | `criterioJulgamento` e `percentualMaiorDesconto` | Preço unitário (V, 1 sem percentual de desconto), maior desconto (D, 2, ou V e 1 com percentual acima de zero) ou critério não confirmado (0, vazio, com ou sem percentual). Só o preço unitário entra nas estatísticas. Valor fora da lista interrompe a coleta |
| `fornecedor_classe`, `fornecedor_documento`, `fornecedor_nome` | regra de mascaramento e cadastro do CNPJ | Nome e documento só para pessoa jurídica que o cadastro do CNPJ confirma como não sendo de uma pessoa só, pela regra de 27/11/2026. Sem o cruzamento, nenhum nome |

Conciliação a cada coleta: total de registros que a API informa por PDM contra o total
gravado, e soma de preço vezes quantidade por PDM antes e depois do tratamento.

### Regra de valores atípicos

Dentro de um grupo de mesmo código e mesma unidade, com pelo menos 20 preços, compara-se o
logaritmo de cada preço com os quartis do grupo. Fica marcado como valor atípico o preço que
passa de 3 vezes a distância entre os quartis, para cima ou para baixo. O logaritmo entra
porque preço varia por proporção: o dobro e a metade ficam à mesma distância. Só entram no
grupo as compras de critério confirmado como preço unitário; as de maior desconto e as de
critério não confirmado não entram nem recebem marcação. Se as de critério não confirmado
entrassem, a parcela marcada nos códigos sorteados quase não mudaria (4,2% com 1,5, em 4.833
preços), mas no PDM da gasolina, com os quatro códigos juntos, os litros marcados com 1,5
passariam de 9 em 188 para 44 em 308 [m05].

**Por que 3, e não o 1,5 clássico.** Nos 4.236 preços dos códigos sorteados, o múltiplo 1,5
marca 179 (4,2%) e o 3 marca 78 (1,8%) [m05, m13]. Foram sorteados 30 preços marcados por
cada múltiplo, e o registro original de cada um foi lido no Compras.gov.br: descrição,
unidade e quantidade escritas pelo órgão, valor estimado e resultado, mais o objeto da compra
e a marca. Os 56 registros distintos foram encontrados [m13].

| Causa provável | Marcados com 1,5 | Marcados com 3 | Marcados só com 1,5 |
|---|---|---|---|
| Unidade: caixa ou fardo no lugar da embalagem, preço por peça, lote com quantidade 1 | 11 | 13 | 2 |
| Especificação: outro produto ou serviço no mesmo código | 6 | 8 | 2 |
| Preço real: registro coerente e valor crível | 10 | 3 | 9 |
| Não deu para saber | 3 | 6 | 2 |
| Digitação ou quantidade | 0 | 0 | 0 |
| Total | 30 | 30 | 15 |

A última coluna são os 15 dos 30 sorteados com 1,5 que o 3 não marca. Cada linha da tabela
completa, em `investigacao/resultados/m13_causas_de_valor_atipico.csv`, traz a evidência e o
link da compra.

Com o múltiplo 3, 21 dos 30 marcados não se comparam com o grupo (unidade errada ou outro
produto) e 3 são preços reais que só estão longe da mediana: 10%, com intervalo de 95% de 3%
a 26% [m13]. Com 1,5, são 17 e 10: 33% de preços reais, de 19% a 51%. Na faixa entre os dois
múltiplos, 9 dos 15 são preços reais, como caixas de lâmina de bisturi a 2,1 vezes a mediana
ou espumadeiras industriais a 2,4 vezes.

Os dois intervalos se sobrepõem, de 19% a 26%, com 30 preços de cada lado. A medição não mostra
que o 3 erra menos; mostra uma diferença que pode ser do sorteio. A escolha do 3 é uma decisão
tomada com essa incerteza, não um resultado medido. A marcação existe para avisar que um preço
talvez não se compare com os outros, e a decisão prefere menos avisos sobre preço comparável,
aceitando o custo descrito abaixo.

O custo do 3 é deixar passar erros. Dos 15 marcados só pelo 1,5, 2 são erro de unidade, e um
é grosseiro: papel higiênico registrado por unidade a R$ 8.500, com quantidade 1, 988 vezes a
mediana [m13]. Nesse grupo, o terceiro quartil é 20 vezes o primeiro (R$ 22,28 contra
R$ 1,11), sinal de que "unidade" ali quer dizer coisas diferentes, e com essa distância entre
os quartis o 3 não alcança o valor. Como erro de unidade foi a causa mais comum nos dois
sorteios, a fase 1 traz uma verificação de unidade ao lado da regra (decisão de 26/11/2026):
preço vezes a capacidade da embalagem perto da mediana do grupo (R$ 0,83 por fardo de 64 rolos
é preço de rolo), ou quantidade 1 com valor de lote. O preço que cair nela recebe a marca
"unidade a conferir" e continua no grupo, nas estatísticas e na tabela; a marca não exclui
nada. Quantos preços ela marca e quantos acerta ainda não foi medido.

É uma descrição estatística. A página explica a regra e lista as causas na ordem em que
apareceram na amostra: unidade diferente da informada, inclusive lote registrado como uma
unidade; outro produto ou serviço no mesmo código; e preço real longe da mediana, por marca,
região, data ou disputa. Digitação e quantidade não apareceram nos 56 registros lidos e
continuam na lista como possibilidade.

### Dois patamares e faixa larga

Decisão de 31/12/2026, para o caso do papel higiênico acima: quando muitas compras lançam a caixa
como unidade, os quartis se afastam e a regra deixa de ver a diferença. No copo de água de 200 ml
publicado nesse dia, 1.055 preços ficam em torno de R$ 0,64 e 468 em torno de R$ 26,98, e nenhum
era atípico. O aviso vale para o grupo inteiro e não tira nada das contas:

- **Dois patamares:** com 20 preços ou mais, se o corte que mais separa os preços, em logaritmo,
  deixa pelo menos 5 preços e um décimo do grupo de cada lado, a mediana de cima é 5 vezes a de
  baixo ou mais, e no máximo um décimo dos preços fica no terço do meio entre as duas. As compras
  do bloco com menos preços levam a marca `outro_patamar`, nas páginas e no CSV. Ela não está no
  Parquet, que mantém o esquema.
- **Faixa larga:** sem os dois blocos, se o terceiro quartil passa de 5 vezes o primeiro. É o mesmo
  limite que já suspende a razão na comparação entre órgãos.

Nos 285.104 registros publicados em 31/12/2026, 259 dos 1.831 grupos com 20 preços ou mais têm dois
patamares, e 186 grupos têm faixa larga. A marca alcança 5.144 preços; 1.130 já eram atípicos. Os
limites são decisões, tomadas olhando esses grupos. Quantos avisos são erro de unidade e quantos
são produtos diferentes no mesmo código não foi medido, e por isso o texto cita as duas causas.

### Tamanho e hospedagem

Medido em 14.656 registros, com as colunas do esquema acima [m11]. Os registros vêm de 42
consultas escolhidas (os 2 códigos da prova de conceito, os 30 códigos sorteados e os 10 PDMs
de materiais variados), não de uma amostra aleatória do acervo.

| Formato | Bytes por registro | Acervo estimado (6,7 milhões de registros) | Faixa de 95% |
|---|---|---|---|
| Parquet comprimido | 31 | 206 MB | 68 a 405 MB |
| JSON | 414 | 2,8 GB | 0,9 a 5,4 GB |
| JSON comprimido | 51 | 343 MB | 112 a 675 MB |

A estimativa do acervo vem de 60 PDMs sorteados e tem faixa larga, de 2,2 a 13,2 milhões de
registros, porque poucos PDMs concentram quase tudo [m06]. A faixa de 95% cobre só essa
incerteza do número de registros: o tamanho por registro entra como valor fixo, sem margem
própria.

Limites lidos na documentação em 13/11/2026:

- [GitHub Pages](https://docs.github.com/en/pages/getting-started-with-github-pages/github-pages-limits):
  site publicado de até 1 GB, repositório de origem com 1 GB recomendado, 100 GB de banda por
  mês e publicação que expira em 10 minutos.
- [GitHub, arquivos grandes](https://docs.github.com/en/repositories/working-with-files/managing-large-files/about-large-files-on-github):
  aviso acima de 50 MiB e bloqueio acima de 100 MiB por arquivo.
- [Cloudflare Pages](https://developers.cloudflare.com/pages/platform/limits/), plano
  gratuito: 20 mil arquivos por site, 25 MiB por arquivo e 500 publicações por mês.
- [GitHub, anexos de versão](https://docs.github.com/en/repositories/releasing-projects-on-github/about-releases),
  lido em 26/11/2026: cada arquivo abaixo de 2 GiB, até 1.000 anexos por versão e nenhum limite
  de tamanho total nem de banda.

O que isso decide:

- **Hospedagem:** GitHub Pages, publicado por fluxo do GitHub Actions (decisão de 25/11/2026).
- Publicar todos os registros em JSON não cabe em 1 GB. Em Parquet cabe, mesmo no limite
  superior da estimativa.
- **Página do item:** um JSON por PDM, com o resumo por código e unidade (quantidade,
  quartis, série mensal, UF) e as compras mais recentes. São 15.043 PDMs ativos, abaixo do
  limite de 20 mil arquivos. O tamanho desses resumos ainda não foi medido; a montagem do
  site terá uma trava que falha se o total passar de 800 MB.
- **Acervo completo:** Parquet por classe e ano, para download e para a exportação.
- **Busca:** índice por nome de PDM (15 mil entradas), e dentro do PDM a lista de códigos. Um
  índice único com os 346 mil itens do catálogo [m06] ficaria pesado para carregar no celular;
  o tamanho dele não foi medido.
- **Dados fora do repositório de código.** Os arquivos gerados vão direto para a publicação
  e não entram no histórico do Git. Entre uma publicação e a seguinte, o acervo tratado fica
  em anexos de versão (release) do GitHub, cada um com a soma de verificação ao lado (decisão
  de 26/11/2026). Só vai para lá dado já mascarado; a coleta bruta nunca sai da minha máquina
  ou do executor do Actions. Pelo limite de 2 GiB por anexo, mesmo o acervo inteiro no limite
  superior da estimativa (405 MB em Parquet) caberia num anexo só.
- **O que pesa de verdade, medido em 01/01/2027.** Com sete classes e 285 mil registros, o site no ar tinha 564 MB. Com mais duas, um
  ensaio sem publicar chegou a 848 MB, e a trava parou a geração. Os resumos em JSON de cada órgão e de cada fornecedor somavam 126 MB,
  nenhuma página os lia, e quase tudo neles já estava na página. Deixaram de ser publicados: hoje são arquivos de trabalho, apagados no fim
  da geração. As páginas de 62 órgãos e de 7 fornecedores, que mostravam só as 200 linhas com mais registros, passaram a trazer a lista inteira.
  Com isso as nove classes couberam: 400 mil registros em 669 MB, dos quais 471 MB são páginas e 121 MB, JSON. Sobram 131 MB até o teto.

## Decisões de 25 de novembro de 2026

- **Cobertura.** A primeira versão cobre só as compras do Compras.gov.br, e a página inicial
  diz isso, sem prometer "todas as compras". As compras municipais feitas em outros sistemas
  entram com a classificação de itens, na fase 3.
- **Fornecedor.** Nenhum nome de fornecedor e nenhum CNPJ de MEI aparecem até o cruzamento
  com a base de CNPJ da Receita Federal, que informa a natureza jurídica de cada CNPJ. Esse
  cruzamento entra na fase 1. A regra da razão social com marca de sociedade (seção 5) não
  basta para exibir nome. Como só o cruzamento diz quem é MEI, a fase 1 não publica nome nem
  documento de fornecedor antes dele.
- **Hospedagem.** GitHub Pages, publicado pelo GitHub Actions, sem dados no histórico do Git.
  O site recebe resumos JSON por PDM e o acervo em Parquet por classe e ano.
- **Valor atípico.** Múltiplo 3. É uma decisão, não um resultado medido: na medição 13 os
  intervalos dos dois múltiplos se sobrepõem, com 30 preços de cada lado (seção "Regra de
  valores atípicos").

## Decisões de 26 de novembro de 2026

- **Acervo entre publicações.** Anexos de versão (release) do GitHub, com soma de verificação
  de cada arquivo. Só dado já mascarado; a coleta bruta nunca sai da máquina ou do executor do
  Actions. Num repositório público o anexo é público como o site, então vale para ele tudo o
  que vale para o site.
- **Verificação de unidade.** Entra na fase 1 como a marca "unidade a conferir", sem excluir o
  preço.
- **README.** Descreve a cobertura real da primeira versão, sem prometer "todas as compras".

## Decisões de 27 de novembro de 2026

- **Mascaramento pelo cadastro do CNPJ.** Ficam sem nome e sem documento: as naturezas 2135,
  2305, 2313, 2321, 4014, 4090 e 4120; a opção pelo MEI; a natureza não informada (0000 e
  8885); e o CNPJ que não aparece na base. Cada código tem teste (`investigacao/privacidade.py`).
- **Sociedade limitada de um sócio só.** O arquivo de sócios é baixado, mas nome de sócio nunca
  é guardado. Ele é lido em fluxo, direto da resposta, sem passar pelo disco nem pelo cache, e
  dele só sai, para cada CNPJ básico de fornecedor, o número de sócios e o tipo do sócio
  (`investigacao/cadastro_cnpj.py`). A limitada fica mascarada quando tem um sócio só pessoa
  física ou quando não tem quadro de sócios. Isto substitui a regra anterior, de nunca baixar o
  arquivo de sócios: baixar, sim; guardar nome, nunca.
- **Download.** O primeiro download roda numa máquina local, não no Actions, para conferir as
  colunas antes de automatizar. Os arquivos vão para `dados/cnpj/`, que fica fora do Git; o de
  sócios não é gravado. O primeiro passo é contar quantos CNPJ básicos com letra aparecem em
  Empresas, Simples e Sócios, sem imprimir nenhum.
- **CNPJ alfanumérico.** Desde 31/07/2026 a Receita emite CNPJ com letras: 14 posições, as 12
  primeiras de 0 a 9 ou de A a Z e os 2 verificadores numéricos; o MEI continua numérico por
  enquanto. Uma função só normaliza o documento, tirando ponto, barra, hífen e espaço e passando
  as letras de a a z para maiúsculas, e o valida pelo dígito verificador do módulo 11 da Receita,
  com o valor de cada caractere igual ao código ASCII menos 48 (`investigacao/documento.py`).
  Qualquer outro caractere torna o documento inválido, e documento inválido fica mascarado. O
  CNPJ zerado fecha a conta do verificador, mas é recusado. O CNPJ básico do cruzamento tem 8
  posições de 0 a 9 ou de A a Z.
- **Natureza jurídica numa regra só.** Inteiro vira texto de 4 dígitos (0 vira "0000"); None,
  vazio e só espaços são natureza ausente; o formato "206-2" perde o hífen; qualquer outro valor,
  como número negativo, decimal ou texto com ponto, fica como veio e cai fora da tabela
  (`normalizar_natureza`). O mascaramento, a contagem de
  natureza fora da tabela e a contagem de natureza ausente da medição 7 usam a mesma regra.

- **Três ampliações, confirmadas.** A mesma regra vale para a sociedade simples limitada (2240),
  que também pode ter um sócio só; o sócio único estrangeiro também mascara, porque pode ser
  pessoa física; e natureza fora da tabela lida em 26/11 fica mascarada até ser conferida. As
  medições contam quantos fornecedores caem em natureza fora da tabela, para essa lista não
  crescer sem ninguém ver. Na natureza que a fonte informa, nenhum dos 3.887 fornecedores pessoa
  jurídica, que somam 19.006 dos 19.608 resultados da amostra, cai fora da tabela. Todas essas
  linhas trazem CNPJ válido só de dígitos, com o dígito verificador conferido; nenhuma traz CNPJ
  alfanumérico [m07]. A medição do cruzamento repetiu a conta com a natureza do cadastro de
  2026-11, e também nenhum fornecedor cai fora da tabela [m15].
- **Só sócio conta.** Do quadro de sócios contam só as linhas com qualificação de sócio ou
  titular, pela tabela de qualificações da Receita (`QUALIFICACOES_DE_SOCIO`, com teste contra a
  tabela gravada [m14]). A qualificação é lida junto com o CNPJ básico e o tipo; nome e documento
  continuam sem sair da linha. Administrador e as demais qualificações da tabela são descartados,
  e qualificação fora da tabela mascara o CNPJ. A limitada de um sócio com administrador
  contratado passa a contar um sócio e fica mascarada.
- **Na dúvida, esconde.** Quadro de sócios sem nenhum sócio, com quantidade que não é inteiro
  positivo ou com tipo fora de 1, 2, 3 e "misto" mascara a limitada. Com um sócio só, qualquer
  tipo que não seja pessoa jurídica mascara.

## Decisões de 28 de novembro de 2026

- **Qualquer sinal de uma pessoa só mascara.** São três sinais: o cadastro do CNPJ, a natureza
  informada no registro da compra (2135 ou uma das seis de uma pessoa só) e a razão social no
  formato de firma individual (raiz do CNPJ no começo ou 11 dígitos no fim). Basta um. O
  motivo é que o cadastro é o de hoje e o nome exibido vem do registro da compra, que pode ser
  de quando a empresa era empresário individual. Natureza informada de limitada, não informada
  ou fora da tabela não é sinal de uma pessoa só; aí vale o cadastro
  (`privacidade.sinal_de_uma_pessoa`). Na medição, o fornecedor fica mascarado se qualquer
  registro dele ficar.
- **CNPJ básico repetido no arquivo de empresas.** Fica mascarado como sem confirmação de
  pessoa jurídica, porque não dá para saber qual linha vale, e entra na contagem com o nome das
  colunas que diferem, sem o conteúdo. Mais de 100 CNPJs básicos repetidos num mês param a
  leitura com erro: aí o arquivo provavelmente está quebrado. O teto é um parâmetro
  (`cadastro_cnpj.TETO_DE_REPETIDOS`). No Simples, repetição com outra opção pelo MEI continua
  parando a leitura.
- **Fornecedor estrangeiro e identificador não reconhecido.** A palavra ESTRANGEIRO no lugar do
  documento vira "fornecedor estrangeiro". Qualquer outro identificador que não é CNPJ válido nem
  CPF vira "identificador não reconhecido". Nenhum dos dois aparece como pessoa física, e os dois
  saem sem nome na primeira versão. Documento ausente com nome continua como pessoa física.
- **Nome exibido quando a compra traz mais de uma razão social.** Vale a razão social do
  cadastro do CNPJ do mês usado. Se o cadastro não trouxer, vale a da compra mais recente, com
  uma ressalva junto do nome. Sinal de uma pessoa só em qualquer variante, inclusive na razão
  social do cadastro, mascara o fornecedor (`privacidade.nome_para_exibir`). A razão social do
  cadastro só é lida para quem a regra já exibe e fica na memória do passo que a usa.
- **Lista de quem fornece.** A regra da limitada de um sócio só continua na primeira versão. Na
  página do item, só os fornecedores visíveis aparecem com nome. Os mascarados ficam numa linha
  por classe, com quantos fornecedores são e que parcela dos preços eles têm. Os preços entram
  inteiros nas estatísticas, com ou sem nome. Antes de publicar, uma tela de exemplo de um dos 48
  códigos em que mais da metade dos preços tem fornecedor mascarado passa por revisão [m16]. Contar
  fornecedores, e não registros, exige o identificador na montagem do site, sem publicá-lo;
  onde ele não aponta um fornecedor só (ESTRANGEIRO, documento ausente), cada registro conta
  como um. Hoje `privacidade.agregar_fornecedores` conta registros e muda na montagem do site.

## Decisões de 23 de dezembro de 2026

- **Confirmação das decisões de 28/11.** Confirmadas a regra do nome exibido pelo cadastro, as
  classes "fornecedor estrangeiro" e "identificador não reconhecido" (ambas sem nome) e a
  apresentação da lista de quem fornece.
- **Pessoa estrangeira no módulo de contratações.** Quando a fonte informa `tipoPessoa = "PE"`,
  o fornecedor passa a ser classificado como "fornecedor estrangeiro", sem nome e sem documento,
  em vez de "identificador não reconhecido".
- **Limitadas com mais de um sócio.** Mantida a regra de 27/11: sociedades limitadas de dois ou
  mais sócios continuam exibidas mesmo quando a razão social não traz palavra de ramo ou empresa.

## Escopo da primeira versão

Entra:

- materiais com código de catálogo comprados pelo Compras.gov.br, a partir da pesquisa de
  preços, começando pelas classes com mais registros e publicando classe por classe;
- página do item com mediana, quartis, distribuição, evolução mensal, UF, valores atípicos,
  marca de unidade a conferir, link para cada compra e exportação em CSV;
- busca por nome, filtros por unidade, UF, esfera e período;
- fornecedor pessoa jurídica com nome e CNPJ, só depois do cruzamento com a base de CNPJ;
- metodologia pública e canal para reportar erro.

Não entra, e o site diz isso com todas as letras:

- compras feitas fora do Compras.gov.br, que são a maior parte das municipais. Elas entram na
  fase 3, com a classificação de itens;
- serviços, porque quase nenhum preço se compara com outro do mesmo código (seção "Serviços") [m22];
- correção pela inflação e comparação entre órgãos parecidos.

A prova de conceito local das páginas dos códigos 462824 e 619112 já existe e não foi
publicada (`investigacao/m09_prova_de_conceito.py`).

## Riscos

**Dados**

- A fonte muda sem aviso. O código de catálogo sumiu de um módulo em abril de 2026. A coleta
  precisa conciliar contagens e avisar quando um campo passa a vir vazio.
- A pesquisa de preços só cobre o Compras.gov.br. Apresentar o site como retrato de todas as
  compras públicas seria falso; a página inicial diz que a primeira versão cobre só o
  Compras.gov.br.
- O preço da pesquisa nem sempre é o resultado da compra. Dos 56 preços marcados cujo
  registro original foi lido, 41 batem com o resultado. Em 8 o item ainda está "em andamento"
  no módulo de contratações, sem resultado, embora a pesquisa traga data de resultado; em 3 o
  item foi cancelado na adjudicação e mesmo assim tem preço; em 4 o resultado é outro valor, e
  em 2 desses a pesquisa mostra quase o valor estimado (R$ 2.530 contra R$ 2.530,76
  estimados e R$ 1.880 homologados) [m13]. São preços marcados, escolhidos por serem
  extremos, então a parcela não vale para o acervo. A fase 1 mede isso numa amostra aleatória
  antes de decidir se confere cada item.
- Preço que não é unitário, unidade com capacidade zerada e especificação diferente no mesmo
  código geram comparações enganosas. Por isso a separação por unidade, só o critério
  confirmado como preço unitário e só a embalagem que diz quanto cabe nela nas
  estatísticas, e a explicação da regra. A fonte também
  muda códigos: um valor de critério desconhecido interrompe a coleta.
- A estimativa de volume tem faixa larga. A trava de tamanho na montagem do site evita uma
  publicação que estoure o limite.

**Privacidade**

- A fonte entrega CPF e nome de pessoa física. Os dados brutos ficam fora do repositório e o
  mascaramento acontece antes de qualquer arquivo publicável. Há testes automáticos com
  registros fictícios.
- A regra da razão social para empresário individual foi medida numa amostra, e um caso pode
  escapar. Por isso o nome só aparece depois do cruzamento com a natureza jurídica do
  cadastro do CNPJ, que entra na fase 1. O canal de erro precisa permitir pedido de retirada.
- O endereço dos arquivos do CNPJ já mudou uma vez sem aviso. O atual foi localizado [m14],
  e a página do gov.br sobre esses dados pede autenticação. Se ele sumir de novo, a fase 1
  publica preços sem fornecedor.
- Empresário individual e MEI não são os únicos CNPJs com nome de pessoa: a tabela de naturezas
  tem outros seis códigos de uma pessoa só, e a sociedade limitada unipessoal não tem código
  próprio (seção 6) [m14]. A regra de 27/11 mascara todos, e a limitada de um sócio só sai do
  arquivo de sócios, contando só as linhas com qualificação de sócio ou titular. Todas as
  qualificações do quadro de sócios de 2026-11 estão na tabela da Receita [m15].
- O cadastro é de hoje, e o nome exibido vem do registro da compra. Uma empresa que era
  empresário individual na data da compra e virou limitada de vários sócios apareceria só pelo
  cadastro com o nome da época, que costuma ser o da pessoa. Na amostra, eram oito dos 1.413
  que o cadastro exibiria [m15]. A regra de 28/11 mascara qualquer sinal de uma pessoa só no
  registro da compra. Continua escapando a firma individual cuja compra não informa a
  natureza (caso da pesquisa de preços) e cuja razão social não tem a raiz do CNPJ nem 11
  dígitos. Na pesquisa de preços, a razão social mascarou 5 dos 1.388 fornecedores que o
  cadastro exibiria [m16].
- O Banco de Preços em Saúde às vezes identifica o paciente na observação de compras judiciais [m24]. O arquivo bruto fica só em `dados/`,
  e `observatorio/bps.py` não lê esse campo.
- Nome de sócio nunca é guardado: o arquivo de sócios é lido em fluxo e só o número e o tipo de
  sócio por CNPJ ficam. Um erro de leitura diz o número da linha, nunca o conteúdo.

**Segurança**

- Descrição, marca e razão social são texto de terceiros. O site escapa tudo ao montar a
  página e neutraliza, no CSV, células que começam com `=`, `+`, `-` ou `@`. A prova de
  conceito já faz isso, com testes que injetam marcação e fórmula.
- O site não carrega script, fonte nem estilo de outro domínio, e tem política de conteúdo
  restritiva.
- Links para a compra só são gerados para o domínio oficial e com identificador numérico.
- Nenhuma chave no repositório. As fontes da primeira versão não exigem chave.
- Fluxos de automação com permissões mínimas, ações fixadas por hash e sem gatilho que rode
  código de terceiros com acesso a segredo.

**Operação**

- Hospedagem gratuita tem limite de banda e pode mudar as regras. Os limites são conferidos
  de novo antes de publicar.
- A carga inicial depende de a API continuar sem limite de requisições no ritmo de uma por
  segundo.

## Fases

As fases propostas no início continuam válidas, com três ajustes que saem das medições e as
decisões de 25/11/2026.

- **Fase 1: materiais com código.** A fonte passa a ser a pesquisa de preços, pelo motivo da
  seção 2. O mascaramento de fornecedor e o cruzamento com a base de CNPJ da Receita entram
  aqui, e não na fase 5, porque a fonte entrega CPF e nome de pessoa física e só o cadastro
  diz quem é MEI. Os arquivos do CNPJ já foram localizados [m14] e baixados uma vez, com o
  leiaute conferido (seção 6) [m15]. Entrega: coleta,
  normalização de unidades, regra de valores atípicos com múltiplo 3, marca de unidade a
  conferir, busca, página do item, filtros, exportação e publicação no GitHub Pages.
- **Fase 2: contexto.** Correção pelo IPCA, comparação entre órgãos parecidos, páginas de
  órgãos e indicador de qualidade dos dados publicados. O indicador mede a publicação
  (campos preenchidos, unidade utilizável, atraso), nunca a conduta do órgão.
- **Fase 3: classificação de itens sem código.** Ganha peso: é o único caminho para as
  compras municipais feitas fora do Compras.gov.br. As municipais são 70% das contratações
  do PNCP na amostra, só 8% delas vieram do Compras.gov.br, e quase não trazem código. Os
  itens com código anteriores a abril de 2026 servem de base de teste. Começa com
  um método simples de semelhança de texto, prioriza precisão, usa limite de confiança e
  publica o acerto por classe. Código inferido nunca se mistura com código informado. O núcleo e a
  medição estão prontos, fora do site [m19]; falta conferir à mão o acerto em texto livre.
- **Fase 4: preços de referência e serviços.** Avaliação concluída em 25/12/2026. A ANP aparece no site em quatro códigos de
  combustível, se a geração a recebe; a CMED está lida, mas ainda não dá para comparar [m20]. Serviço, SINAPI e FIPE foram medidos e
  ficam fora do site [m22]. Fica em aberto, sem data, casar à mão os medicamentos mais comprados. O registro da Anvisa que o Banco de
  Preços em Saúde informa pode poupar parte desse trabalho [m24].
- **Fase 5: fornecedores e controle.** Perfil de pessoa jurídica com o cadastro do CNPJ (o
  cruzamento em si já vem da fase 1), sanções (CEIS e CNEP), concentração de mercado,
  tribunais de contas, dados para download e avisos de novos dados. As páginas de fornecedor e os avisos de novos dados estão prontos. A leitura e o cruzamento das
  sanções estão prontos, fora do site [m21]; falta decidir se e como sanção e concentração aparecem. Os tribunais de contas foram
  avaliados [m23]: o do Rio Grande do Sul tem preço unitário de compra municipal, com leitor pronto e fora do site, à espera da
  correspondência de itens; os outros não têm preço comparável. O Banco de Preços em Saúde também foi avaliado [m24]: tem preço
  municipal com código de catálogo e leitor pronto, fora do site enquanto não se resolver a licença, o link do registro e a compra em dobro.

## Limitações desta investigação

- **Amostras por conglomerado.** As amostras de itens e de resultados sorteiam dias dentro
  de cada mês, consultam o total de páginas de cada dia e sorteiam as páginas na proporção
  desse total, com semente fixa. Uma página traz itens vizinhos, muitas vezes da mesma
  compra, e só entram os dias sorteados. Os intervalos de 95% reamostram páginas inteiras e
  captam a variação entre páginas, não a variação entre dias que ficaram de fora. Dias com
  poucos itens podem não receber página: 7 dos 24 dias sorteados, todos com menos de 500
  itens, ficaram sem nenhuma [m03].
- **Linhas repetidas.** Itens com mais de uma linha têm mais chance de entrar, e uma linha
  do mesmo item numa página não sorteada pode esconder um resultado.
- **Esfera.** Vem do cadastro de unidades, não do item; 410 dos 45.513 itens ficaram sem
  esfera [m03].
- **Classe.** Só existe para item com código, então a quebra por classe descreve os itens
  com código.
- **Linhas sem a compra.** Na amostra de itens, 2.015 linhas vêm com `idCompra` sem os 17 algarismos. Nelas o
  `idCompraItem` vira só o número do item, e itens de compras diferentes ficam com a mesma chave. A medição 3
  as reduz a 451 itens, 1% da amostra. A medição 19 as deixa de fora.
- **Classificação.** O catálogo usado é o de novembro de 2026, posterior às compras do teste. O intervalo
  reamostra compras inteiras e não capta os dias que ficaram fora da amostra [m19].
- **Reprodução.** Os scripts refazem os números a partir das respostas guardadas no cache
  local. Sem o cache, eles consultam as fontes de novo e podem encontrar dados diferentes.
- **Respostas sem script no cache.** O cache guarda 4 respostas da pesquisa de preços, com 518
  linhas, e 3 respostas de erro 400 que nenhum script versionado gera, e nenhuma medição as lê
  [m16]. Pelo registro de chamadas, são
  sondagens de 13/11/2026 (03:07 e 03:57 UTC), feitas antes das medições para ver o formato da
  resposta e quais valores de `tipo` a consulta aceita, e duas escolhas de PDM ("pneu bicicleta"
  e "cimento branco") de uma versão da medição 5 anterior ao primeiro commit dela, quando a regra
  de escolha era outra. Elas ficam no cache e fora das medições.
- **Chave na medição 11 e classes nas medições 3, 5 e 9 (atualizado em 23/12/2026).** A medição 11
  passou a juntar os registros pela chave `idItemCompra` (14.656 registros, incluindo os 102 que
  `idCompraItem` deixava de fora), e as medições 3, 5, 9 e 11 foram rodadas de novo só do cache
  com as classes "fornecedor estrangeiro" e "identificador não reconhecido". Na medição 16, o
  campo que media o efeito histórico da chave antiga na medição 11 continua no resultado.
- **PNCP.** Três dias e 80 contratações para os itens. Serve para ordem de grandeza.
- **Dez materiais.** Escolhidos por nome, não sorteados, e com até 500 registros cada.
- **Causas de valor atípico.** São 30 preços por múltiplo, concentrados em 14 e 13 códigos;
  leite em pó responde por 6 dos 30 sorteados com 1,5 e 5 dos 30 com 3 [m13]. A população
  conta linhas, como a medição 5: 4.236 linhas de 4.208 itens. Os intervalos de 95% não
  levam em conta essa concentração. A causa é leitura do registro, com a evidência de cada
  caso gravada no script; "valor crível" depende de conhecer o preço do produto, e "preço
  real" quer dizer que o registro não mostra erro, não que o preço tenha sido conferido com o
  órgão.
- **Arquivos do CNPJ.** A medição 14 lista pastas e lê só as tabelas de naturezas e de
  qualificações. A medição 15 baixou Empresas, Simples e Naturezas de 2026-11, conferiu as
  colunas e leu os sócios em fluxo, numa máquina local; o GitHub Actions ainda não rodou nada
  disso. Estabelecimentos não foi baixado e o `cnpj.tar.gz` não foi aberto. O
  redirecionamento da raiz do domínio veio do cache de 13/11; as listagens de 26/11 e de 28/11,
  feitas com o mesmo identificador de compartilhamento, mostram que ele continuava valendo.
- **Cruzamento com a amostra.** As compras da medição 7 são de 2025-11 a 2026-10, e o cadastro
  é o de 2026-11: natureza, opção pelo MEI e quadro de sócios podem ter mudado entre as duas
  datas. A amostra é por conglomerado, então as proporções valem para ela, não para o acervo.
- **Cruzamento com a pesquisa de preços.** As compras vão de 2021 a 2026, e o cadastro é o de
  2026-11. Os registros não são amostra aleatória: dois códigos inteiros, a primeira página, na
  ordem da API, de 30 códigos sorteados e de 10 materiais por PDM, e os 10 primeiros registros
  de 60 PDMs sorteados. As parcelas valem para esses 15.005 registros [m16]. Sem o arquivo de
  Estabelecimentos, que não foi baixado, não dá para saber a situação cadastral do fornecedor.
