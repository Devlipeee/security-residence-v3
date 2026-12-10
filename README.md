# Security Residence

Aplicação web local para gerenciar pessoas, permissões de acesso, encomendas e registros de uma residência. O projeto usa Flask, SQLite e páginas Jinja; a verificação facial usa modelos locais e a liberação é apenas visual/simulada.

## Requisitos

- Windows 10/11
- Python 3.12 recomendado
- VS Code (opcional)
- Webcam para testar os recursos de câmera

## Instalação no Windows

Abra a pasta do projeto no VS Code. No terminal do VS Code, confirme que a pasta atual contém `app.py` e execute:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

Se o terminal terminar em `\templates` (como no erro apresentado), volte um nível antes de executar os comandos:

```powershell
Set-Location ..
```

Se `py -3.12` não for reconhecido, instale o Python 3.12 e habilite o Python Launcher durante a instalação.

## Criar a conta de administrador

Antes do primeiro acesso, crie a conta administrativa:

```powershell
.\.venv\Scripts\python.exe -m flask --app app:create_app create-admin
```

Informe o e-mail, nome e senha quando solicitado. Não há senha padrão. A senha precisa ter de 10 a 128 caracteres.

## Contas públicas de demonstração

Para demonstrar o sistema sem usar o banco local que contém os cadastros reais, abra um terminal PowerShell na raiz do projeto e selecione um banco separado:

```powershell
$env:SR_DATABASE = "instance\demo.sqlite3"
.\.venv\Scripts\python.exe -m flask --app app:create_app seed-demo
.\.venv\Scripts\python.exe app.py
```

O comando cria contas fictícias de administrador, supervisor, porteiro e seis moradores responsáveis pelas Casas 10, 19, 27, 34, 41 e 49, e recusa um banco que já tenha dados. As senhas são armazenadas como hashes. Mantenha `SR_DATABASE` definido nesse terminal para continuar usando o banco de demonstração; sem essa variável, o aplicativo usa `instance\residence.sqlite3`.

Credenciais públicas para demonstração local:

| Perfil | E-mail | Senha |
|---|---|---|
| Porteiro | `porteiro01@securityresidence.com` | `Porteiro123` |
| Supervisor | `supervisor@securityresidence.com` | `Supervisor123` |
| Administrador | `Admin123@adm.com` | `Admin12345` |
| Morador — Casa 10 | `morador10@example.test` | `Morador10!` |
| Morador — Casa 19 | `morador19@example.test` | `Morador19!` |
| Morador — Casa 27 | `morador27@example.test` | `Morador27!` |
| Morador — Casa 34 | `morador34@example.test` | `Morador34!` |
| Morador — Casa 41 | `morador41@example.test` | `Morador41!` |
| Morador — Casa 49 | `morador49@example.test` | `Morador49!` |

Na área financeira, administrador acessa os lançamentos detalhados, supervisor vê os totais consolidados e moradores veem os custos comuns e somente as cobranças da própria unidade. A portaria não tem acesso à área financeira. Ao gerar cobranças, o responsável principal com login recebe uma notificação interna com link para o documento.

As credenciais deste quadro são fictícias e exclusivas para demonstração local. Não as reutilize em uma instalação real nem exponha o servidor de demonstração à internet.

## Iniciar e abrir o site

Na raiz do projeto, inicie o servidor:

```powershell
.\.venv\Scripts\python.exe app.py
```

Mantenha o terminal aberto e acesse no navegador:

```text
http://127.0.0.1:5000/
```

Encerre o servidor com `Ctrl+C`.

### Importante sobre os arquivos HTML

Os arquivos de `templates\` **não são páginas HTML independentes**. São templates Jinja que contêm expressões como `{{ ... }}` e `{% ... %}`, dependem dos dados do Flask e usam `base.html`. Abrir um deles por duplo clique ou pelo endereço `file://` mostrará o código Jinja sem aplicar a página completa. Para visualizar e usar o site, inicie o servidor e navegue pelas rotas no endereço `http://127.0.0.1:5000/`.

## Primeiro uso

1. Abra a página inicial e envie a solicitação de cadastro do morador.
2. Entre com a conta administrativa criada acima e aprove a solicitação em **Solicitações**.
3. Entre com a conta do morador aprovada para cadastrar pessoas da casa e configurar permissões.
4. Use **Portaria** para testar a câmera. O navegador pode pedir permissão para acessá-la.

Não há contas nem senhas padrão. O administrador é criado pelo comando acima; moradores se cadastram pela página inicial e só entram depois da aprovação. Depois de entrar como administrador, abra **Equipe** para criar contas de supervisor e porteiro e definir a senha inicial por um canal seguro.

### Perfis de acesso

- **Administrador/síndico:** gestão geral, solicitações, equipe e finanças; consulta permissões sem concedê-las ou revogá-las.
- **Supervisor:** consultas gerais, finanças, consulta de permissões e correção de nome/telefone de cadastros comuns. Não aprova solicitações nem altera permissões.
- **Porteiro:** verifica acessos, registra recebimento/retirada de encomendas e consulta somente os totais financeiros consolidados. A aba **Notificações** mostra avisos de permissões; as operações ficam associadas à conta do operador.
- **Morador responsável:** consulta encomendas e administra pessoas e permissões da própria unidade; acompanha apenas os totais financeiros consolidados e as cobranças e investimentos da própria unidade.

O morador responsável é o único perfil que pode conceder ou revogar permissões, sempre para pessoas vinculadas à própria unidade. Administradores e supervisores consultam as permissões ativas, programadas e históricas. A portaria, o administrador e o supervisor podem consultar a aba **Notificações**, que registra avisos internos quando uma autorização é concedida, atualizada ou revogada. O sistema não envia mensagens pelo WhatsApp; o morador pode avisar a portaria por esse canal também, se desejar. O servidor aplica essas restrições nas rotas; ocultar uma opção no menu não é usado como controle de autorização.

Na página de encomendas, administrador e porteiro registram recebimentos e retiradas; supervisor e moradores têm acesso de consulta conforme o perfil e a unidade. A foto é opcional, limitada a 5 MB e mantida localmente em `instance\package-photos`; moradores só podem abrir fotos de encomendas da própria unidade.

### Custos e transparência

O administrador registra despesas, importa CSV com etapa de conferência, define orçamentos, anexa comprovantes, fecha competências, configura a taxa condominial e gera cobranças por unidade. Benfeitorias aprovadas ou executadas podem ser rateadas entre todas as unidades cadastradas, inclusive as desocupadas. O supervisor, o porteiro e os moradores veem apenas totais consolidados; o morador também vê somente cobranças e rateios da própria unidade. Os comprovantes são servidos apenas a administradores.

O sistema gera documentos PDF de acompanhamento e cobrança. O estado da cobrança é informativo; este protótipo não processa pagamentos.

### Login com Google ou Apple (opcional)

O login social só aparece quando as credenciais do provedor estiverem configuradas. Ele não cria contas: aceita apenas uma conta já existente, ativa e aprovada, com e-mail confirmado pelo provedor igual ao e-mail cadastrado no sistema.

Configure as variáveis no PowerShell antes de iniciar o servidor. Não publique nem compartilhe os segredos:

```powershell
$env:SR_GOOGLE_CLIENT_ID = "ID do cliente Google"
$env:SR_GOOGLE_CLIENT_SECRET = "Segredo do cliente Google"
$env:SR_GOOGLE_REDIRECT_URI = "http://127.0.0.1:5000/auth/google/callback"
```

Cadastre exatamente essa URL de retorno nas credenciais OAuth do Google. Para o Apple, configure `SR_APPLE_CLIENT_ID`, `SR_APPLE_CLIENT_SECRET` e `SR_APPLE_REDIRECT_URI`; o segredo é um JWT de cliente gerado com a chave privada `.p8` do Sign in with Apple. A URL de retorno Apple precisa usar HTTPS e um domínio público configurado na Apple. Ao habilitar Apple, defina também `$env:SR_SESSION_COOKIE_SECURE = "1"` e execute atrás de HTTPS. OAuth Apple não funciona no endereço local `127.0.0.1`.

## Diagnóstico

Para verificar os modelos faciais e o catálogo sem iniciar o servidor:

```powershell
.\.venv\Scripts\python.exe maintenance.py check
```

O relatório é gravado em `instance\relatorio-diagnostico.txt`. A verificação não testa uma webcam física. O endpoint `http://127.0.0.1:5000/health` informa se o servidor está respondendo.

## Arquivos e dados

- `app.py`, `access.py`, `database.py`: servidor, regras de acesso e banco.
- `templates\`: páginas Jinja do site.
- `static\`: CSS e JavaScript.
- `models\`: modelos faciais locais.
- `condominio.json`: catálogo inicial de unidades e áreas.
- `instance\`: banco SQLite, chave da sessão, logs e relatórios criados durante o uso.

Não apague `instance\residence.sqlite3` se quiser preservar os cadastros. O banco contém dados locais do sistema.

Ao atualizar um banco antigo para o esquema de equipe (v4), o programa preserva os IDs, contas e relações e cria um arquivo `instance\backup-antes-v4-*.sqlite3` antes da migração.

## Limitações e segurança

Este é um protótipo acadêmico local. Não exponha o servidor à internet nem use o resultado facial como único fator de segurança. O sistema não possui prova de vida e não aciona um portão físico. Informe as pessoas sobre a coleta facial e use o recurso com supervisão.

Mais detalhes de validação e limitações estão em [`docs\TESTES.md`](docs/TESTES.md) e [`docs\GUIA_TECNICO.md`](docs/GUIA_TECNICO.md).
