# ✈️ Radar de Passagens

Bot que procura passagens em promoção saindo de **Porto Alegre (POA)** e **São Paulo (GRU)**, roda sozinho no GitHub a cada 3 horas, avisa pelo **Telegram** e mostra tudo num **painel web**.

## Como funciona

1. A cada 3 horas, o GitHub roda o `bot.py`.
2. O bot consulta a base de preços da Travelpayouts (Aviasales) para cada destino do `config.yaml`.
3. Filtra pela duração da viagem, pelos períodos bloqueados e pela antecedência mínima.
4. Compara com a **média** da rota. No começo usa o preço de referência do config; depois de 5 dias de histórico, passa a usar a média real calculada pelo próprio bot.
5. Se estiver X% abaixo da média, manda um alerta no Telegram (sem repetir a mesma rota e mês, a não ser que caia mais 5% ou passe 7 dias).
6. Salva o histórico em `data/historico.csv` e atualiza o painel em `docs/`.

## Instalação

### 1. Token da Travelpayouts
1. Crie uma conta grátis em https://www.travelpayouts.com
2. No perfil, procure a seção de API (às vezes listada como "API token" ou "Developers") e copie o token.

### 2. Bot do Telegram
1. No Telegram, abra o **@BotFather** e envie `/newbot`.
2. Escolha um nome (ex.: Radar de Passagens) e um usuário terminado em `bot` (ex.: `radar_lucas_bot`).
3. Copie o **token** que ele mandar.
4. Abra o seu bot novo e envie qualquer mensagem (ex.: "oi").
5. No navegador, abra: `https://api.telegram.org/botSEU_TOKEN/getUpdates`
   (troque SEU_TOKEN pelo token, mantendo o "bot" na frente).
6. Procure `"chat":{"id":` e copie o número (ex.: `123456789`). Esse é o **chat id**.

### 3. Repositório no GitHub
1. Crie uma conta em https://github.com (se ainda não tiver).
2. Clique em **New repository**, dê o nome `radar-passagens` e marque **Public**. Público dá minutos ilimitados e painel grátis; os tokens ficam protegidos nos Secrets.
3. Na página do repositório: **Add file → Upload files**, arraste **todo o conteúdo** da pasta descompactada (incluindo a pasta `.github`) e clique em **Commit changes**.
   - Se a pasta `.github` não subir (ela fica oculta em alguns computadores): **Add file → Create new file**, digite o nome `.github/workflows/bot.yml`, cole o conteúdo do arquivo e salve.

### 4. Guardar os tokens (Secrets)
Em **Settings → Secrets and variables → Actions → New repository secret**, crie 3 secrets:

| Nome | Valor |
|---|---|
| `TRAVELPAYOUTS_TOKEN` | token da Travelpayouts |
| `TELEGRAM_TOKEN` | token do BotFather |
| `TELEGRAM_CHAT_ID` | número do chat id |

### 5. Testar
1. Aba **Actions** → se aparecer um aviso, clique em **I understand… enable workflows**.
2. Clique em **Bot de passagens → Run workflow**, marque **"Só mandar mensagem de teste no Telegram"** e rode. Deve chegar "✅ Bot de passagens conectado!".
3. Rode de novo **sem** marcar a opção: é a primeira busca de verdade (leva uns 3 minutos).

### 6. Ligar o painel
1. **Settings → Pages**.
2. Em *Source*: **Deploy from a branch** → branch **main**, pasta **/docs** → **Save**.
3. Em 1–2 minutos aparece o link (algo como `https://SEU-USUARIO.github.io/radar-passagens/`). Salve na tela inicial do celular.

## Ajustes

Tudo fica no `config.yaml`, que dá para editar direto no GitHub pelo lápis:
- `periodos_bloqueados`: datas em que você já tem viagem
- `duracao`: dias de viagem (longa/curta)
- `desconto_minimo`: % abaixo da média para alertar
- `grupos`: destinos, origens, época preferida e preço de referência
- `exploracao`: países "incomuns" e tetos de preço

Para mudar a frequência, edite a linha `cron` em `.github/workflows/bot.yml`.

## Observações
- Os preços vêm de buscas recentes na base da Aviasales: são ótimos para detectar promoção, mas sempre confira no Google Flights ou no site da companhia antes de comprar.
- O preço é por pessoa, ida e volta, em reais.
- Promoções em milhas (LATAM Pass, Smiles, Azul) não estão nessa base; elas continuam com a tarefa agendada do Claude.
