# Testes e roteiro de validação

## Evidências desta entrega

Os ensaios abaixo foram efetivamente executados no ambiente de desenvolvimento Linux, com Python 3.12.14, OpenCV 4.12.0 e NumPy 2.2.6. Eles não equivalem a validação em Windows 11 nem em câmera física. A máquina de Felipe ainda precisa cumprir o roteiro manual.

| Ensaio | Resultado observado | Limite da evidência |
|---|---|---|
| `unittest discover -s tests -v` | 31 testes passaram; execução registrada de 5,963 s | Esse tempo é da suíte, não latência facial |
| Modelos em caminho com acentos | Carregamento e inferência concluídos | Executado no Linux; ainda validar Windows |
| Importação da base anterior de teste | Hash da origem inalterado, senha válida, histórico preservado, backup criado; destino existente rejeitado | Usou base representativa de ensaio, não o banco privado do usuário |
| Integração com YuNet/SFace reais | Uma imagem cadastrada; consulta conhecida autorizada; área incompatível negada; outro rosto negado | Fotografias públicas estáticas; consulta conhecida deriva da foto cadastrada |
| Navegador Chromium | Fluxo completo, nenhuma exceção JavaScript, telas de 1440×1000 e 390×844 | Câmera simulada e dados de teste; não webcam física |

Arquivos com resultados: `test-results.txt`, `face-smoke-results.json` e `browser-results.json`. As imagens `tela-*.png` são capturas da aplicação rodando durante esse ensaio. Os nomes, números e a fotografia de astronauta dessas telas pertencem ao teste, não a moradores reais.

### O que os testes automatizados verificam

`test_system.py` cobre autenticação, CSRF, limitação de tentativas, cadastro público sem elevação de perfil, aprovação, separação entre moradores, bloqueio de alterações em cadastros alheios, dados pessoais, troca de senha, políticas de áreas, início e fim das liberações, estado da pessoa/responsável, registro de decisão e falha de processamento, catálogo e escape HTML.

Os testes de gravação/substituição de foto usam uma extração facial controlada para isolar as transações do banco. O teste de decisão com vetores sintéticos verifica a passagem identificação → autorização → registro. Esses casos não demonstram acurácia do modelo. Há também testes reais de inicialização dos modelos. `test_import.py` testa importação, compatibilidade e preservação da origem.

`face_smoke_optional.py` complementa esses testes com o modelo real. Usa `skimage.data.astronaut()` e `skimage.data.camera()`. A similaridade da consulta conhecida foi 0,998352 e a da outra fotografia 0,157260 nesta execução. São valores de cosseno de dois exemplos; não são porcentagens de certeza, FAR, FRR ou precisão do sistema.

`browser_smoke_optional.cjs` verifica página inicial, solicitação de conta, aprovação administrativa, login do morador, visitante, captura de uma foto, gravação real, liberação, edição dos próprios dados, reconhecimento autorizado, área negada, histórico administrativo e layout móvel.

## Repetir a suíte principal no Windows

Após instalar as dependências, na pasta do projeto:

```powershell
.\test_windows.bat
.\diagnostico_windows.bat
```

O primeiro deve concluir com `OK`; não confunda a mensagem de pausa do BAT com aprovação dos testes. Leia o resumo imediatamente anterior. Os bancos de ensaio são temporários e não substituem seu cadastro real.

## Abrir e conferir as páginas no navegador

Os arquivos em `templates\` são templates Jinja, não páginas HTML estáticas. Eles usam variáveis do Flask, herdam `base.html` e carregam CSS/JavaScript pelas rotas `/static/`. Abrir um `.html` diretamente pelo Explorador (`file://`) ignora o Flask; por isso, o conteúdo pode aparecer sem dados, sem estilos ou com expressões como `{{ ... }}`.

Para ver o site, abra um PowerShell na pasta do projeto. Se as dependências ainda não estiverem instaladas no ambiente virtual, instale-as primeiro:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Inicie o servidor:

```powershell
.\.venv\Scripts\python.exe app.py
```

Depois, acesse `http://127.0.0.1:5000/`. Use o menu do site ou as rotas como `/login`, `/dashboard`, `/people`, `/packages` e `/settings`; páginas administrativas exigem uma conta de administrador. Mantenha o servidor aberto enquanto navega e encerre-o com `Ctrl+C`.

O diagnóstico confere arquivos e hashes dos modelos, executa inferência e valida o catálogo. O relatório fica em `instance\relatorio-diagnostico.txt`. Isso não testa a webcam nem calibra o reconhecimento.

## Roteiro manual obrigatório na sua máquina

Use pessoas que conheçam a finalidade do ensaio. Mantenha um operador supervisionando. Não conecte um portão físico.

| Passo | Operação | Resultado esperado |
|---|---|---|
| 1 | Importar a versão anterior em pasta nova | Administrador entra com a mesma senha; histórico antigo disponível |
| 2 | Cadastrar um novo morador pela página inicial | Conta fica pendente e não ganha acesso escolhendo uma casa |
| 3 | Administrador confirma o vínculo na tela Solicitações | Morador aprovado consegue entrar |
| 4 | Morador abre Pessoas da casa e cadastra visitante | Unidade deriva da conta; não existe escolha livre de casa |
| 5 | Tentar abrir `/history`, `/requests`, `/settings` como morador | Acesso bloqueado pelo servidor |
| 6 | Em Foto, ativar webcam e capturar um rosto nítido | Uma foto aparece na prévia; o aviso precisa ser marcado |
| 7 | Validar e salvar foto | Mensagem de sucesso; cadastro facial aparece na pessoa |
| 8 | Salvar sem rosto, foto desfocada ou duas pessoas | Rejeição; a foto válida anterior é preservada |
| 9 | Morador libera Portaria para o visitante, com período atual | Liberação aparece com data inicial/final |
| 10 | Administrador abre Portaria e verifica o visitante | Pessoa reconhecida, autorização e evento no histórico |
| 11 | Selecionar Academia, não permitida para visitante no catálogo inicial | Negação mesmo que a pessoa seja identificada |
| 12 | Revogar a liberação, testar fora do período ou desativar a pessoa | Negação e motivo no histórico |
| 13 | Apresentar pessoa não cadastrada | Acesso negado; eventual falso aceite deve ser registrado como falha |
| 14 | Desativar o morador responsável e tentar o acesso do convidado | Negação mesmo que a liberação individual esteja vigente |
| 15 | Morador tenta editar pessoa de outra conta | Bloqueio; não basta ocultar o botão |
| 16 | Alterar nome, telefone/e-mail em Meus dados com senha atual | Dados salvos e novo login solicitado; perfil/casa não mudam |
| 17 | Apagar cadastro facial pelo botão correspondente | A pessoa deixa de ser identificável por essa referência |
| 18 | Reiniciar o servidor | Contas, foto e liberações persistem |

Repita 6–13 com a webcam real em iluminação e posições diferentes. Não substitua esse teste por apresentar a mesma foto à câmera; isso verifica reprodução de imagem, não desempenho com pessoas ao vivo.

## Quando aparecer um erro

1. Anote tela, ação, horário e referência exibida. Não apague o banco.
2. Execute `diagnostico_windows.bat` e leia o relatório.
3. Se câmera não abrir, confirme permissão do navegador e use `http://127.0.0.1:5000`. Feche outros programas usando a webcam. A opção de escolher JPG/PNG ajuda a separar erro da câmera de erro do processamento.
4. Se a foto for recusada por qualidade, capture uma imagem frontal, nítida, com um único rosto bem iluminado.
5. Se houver falha interna, consulte `instance\diagnostico.log`. Para solicitar suporte, envie o relatório e o trecho relacionado à referência. Não envie sua senha, banco completo nem fotografias pessoais.
6. Arquivo de modelo ausente ou alterado: extraia novamente a pasta `models` do ZIP original. Não substitua pesos por um arquivo com outro nome apenas para contornar a validação.

## Ensaios opcionais de desenvolvimento

Não são necessários para o uso da aplicação. Eles acrescentam dependências de teste, ausentes de `requirements.txt` deliberadamente.

```powershell
.\.venv\Scripts\python.exe -m pip install scikit-image==0.25.2
.\.venv\Scripts\python.exe tests\face_smoke_optional.py
.\.venv\Scripts\python.exe tests\make_test_video.py
```

Para o teste de navegador, instale Node.js e Playwright em ambiente de desenvolvimento. Na raiz do projeto:

```powershell
npm install --no-save playwright
npx playwright install chromium
.\.venv\Scripts\python.exe tests\browser_server_optional.py
```

Esse servidor é descartável, usa a porta 5001 e possui credencial pública exclusivamente de teste. Não o use como servidor do condomínio. Em outro PowerShell, na mesma pasta:

```powershell
$env:SR_TEST_VIDEO = (Resolve-Path .\camera-teste.y4m).Path
node tests\browser_smoke_optional.cjs
```

O script grava novamente as imagens de teste em `docs`. Encerre o servidor de teste com Ctrl+C ao terminar. O vídeo representa uma fotografia estática pública e demonstra justamente por que não há prova de vida.

## Como avaliar no TCC sem inventar resultados

Monte um protocolo antes da coleta: número de participantes, consentimento/informação, câmera, distância, iluminação, quantidade de tentativas e regra de classificação. Separe a foto de cadastro das capturas de teste. Registre identidade esperada, identidade retornada, área, autorização esperada, decisão, motivo e condições. Avalie reconhecimento e autorização separadamente.

| Sessão | Participante codificado | Condição | Identidade esperada/obtida | Decisão esperada/obtida | Tempo medido | Observação |
|---|---|---|---|---|---|---|
| A preencher | A preencher | A preencher | A preencher | A preencher | Somente se cronometrado | A preencher |

Calcule taxas apenas com denominadores explícitos e amostra documentada. Relate falsos aceites, falsas rejeições e testes não realizados. Os 31 testes de software não substituem essa avaliação biométrica. Não houve ensaio de carga, prova de vida, operação de portão físico ou certificação de segurança.
