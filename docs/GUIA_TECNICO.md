# Desenvolvimento, mudanças e compreensão do código

## 1. O que foi alterado e por quê

| Problema ou solicitação | Implementação da v2 | Limite ou cuidado |
|---|---|---|
| Cadastro facial e portaria apresentavam falha interna | Novo módulo YuNet/SFace, arquivos ONNX incluídos e verificados por SHA-256, leitura em memória, diagnóstico e log com referência | A causa exata no computador de Felipe não foi confirmada sem o traceback original |
| Caminho Windows contém “Área de Trabalho” | Python lê os modelos por `Path.read_bytes`; OpenCV recebe arrays de bytes, não o caminho | Testado com nomes acentuados em Linux; precisa de ensaio no Windows |
| Cinco capturas eram exigidas | Um único recorte e um vetor por pessoa na tabela `face_profiles` | Uma foto reduz a variedade de referência; a precisão não foi medida |
| Liberações dependiam do administrador | Morador cria pessoas vinculadas a si e define períodos/áreas | Não pode gerir terceiros de outra conta/casa nem inventar novas áreas |
| Nome livre de unidade/área gerava dados inválidos | Catálogo pré-definido e seleção por lista | Casas 01–50 são exemplos; a lista real não foi fornecida |
| Meus dados só permitia senha | Edição de nome, e-mail e telefone com confirmação por senha | Unidade e perfil não são editáveis pelo próprio morador |
| Histórico/solicitações visíveis ao morador | Rotas, exportação e menus exclusivamente administrativos | Morador continua vendo sua lista de pessoas e as liberações delas |
| Faltava cadastro público inicial | Página inicial com formulário; login separado no mesmo site | Conta pendente até validar vínculo com a casa, sem autoelevação de perfil |
| Interface precisava seguir a referência minimalista | Visual escuro, contraste azul, cartões, tipografia e menu próprios | Não foram copiados integralmente os templates enviados |
| Erro facial ficava genérico | Erros corrigíveis da foto, falha de instalação e erro interno são distintos | Log técnico continua restrito ao computador e ao administrador |
| Atualização poderia perder dados | Importação em cópia, backup e migração com versão de esquema | Fotos antigas exigem nova coleta; permissões legadas precisam de revisão |

Os prints recebidos mostram erros, mas não revelam o stack trace. O caminho acentuado e o uso de `CascadeClassifier` por nome de arquivo são uma hipótese plausível para o problema anterior. Não é correto afirmar que essa foi a causa comprovada. A nova implementação remove esse ponto, testa os modelos antes do uso e permite obter evidência técnica se outra falha ocorrer.

## 2. Análise dos modelos anexados

As seis capturas mostram as telas da v1 e seus erros. O arquivo de texto contém referências de HTML/CSS e exemplos de navegação. Foram úteis a hierarquia visual, tema escuro, campos identificáveis e divisão entre painéis. Não foram aproveitados números fixos de usuários/eventos, promessa de “24/7”, efeito REC sem gravação, bloqueio apenas no JavaScript ou autenticação baseada exclusivamente em `localStorage`.

O exemplo Python `return "Felipe", 0.95` não identifica pessoas; ele entrega uma identidade fixa ao detectar qualquer rosto. Esse comportamento não foi implementado. O exemplo `cv2.VideoCapture` + `imshow` é próprio de uma aplicação de desktop e abriria a câmera do servidor; a aplicação web usa `getUserMedia` para a webcam do navegador, encaminhando o JPEG ao backend.

Não há cópia de um produto comercial ou projeto pronto com nomes trocados. Há uso declarado de bibliotecas e pesos de modelos pré-treinados, com integração específica às regras do projeto. O processo contou com assistência de IA e precisa ser relatado com transparência no TCC.

## 3. Estrutura efetiva

| Arquivo/pasta | Responsabilidade |
|---|---|
| `app.py` | Rotas Flask, autenticação, validações dos formulários e coordenação das operações |
| `access.py` | Pertencimento a casa/responsável, políticas, períodos e decisão de autorização |
| `database.py` | Conexão SQLite, validação do catálogo, migração e backup prévio |
| `schema.sql` | Esquema da base nova, restrições e índices |
| `recognition.py` | JPEG, validação de rosto, YuNet, alinhamento, SFace e comparação |
| `maintenance.py` | Diagnóstico local e importação sem sobrescrita |
| `condominio.json` | Catálogo inicial de casas e áreas |
| `models/` | Dois ONNX, licenças originais e manifesto de origem/hashes |
| `templates/` | Páginas Jinja com base e tabela de eventos reutilizadas |
| `static/style.css` | Flexbox, paleta, formulários, cartões e adaptação de largura |
| `static/camera.js` | Ativar/desligar, selecionar uma foto, prévia, salvar e consultar acesso |
| `static/app.js` | Confirmações e campos de período contínuo |
| `tests/` | Suíte automática, ensaio facial e ensaio opcional de navegador |
| `docs/` | Explicações, resultados e capturas de execução |
| `instance/` | Criada durante uso: banco, chave, log, relatório e backups; não distribuída |

São seis módulos Python de aplicação com responsabilidades identificáveis. Não há microsserviços, Docker, ORM, SPA ou dependência de serviços externos em tempo de uso. Modelos são locais; a internet é necessária apenas para obter pacotes na instalação inicial.

## 4. Módulos, integração e explicação para a banca

### A — Contas e perfis (`app.py` e templates de entrada)

**Finalidade:** distinguir operador administrativo de morador e controlar quem pode entrar no painel.

`register` valida nome, e-mail, senha/confirmacão, aviso e unidade do catálogo. O servidor impõe `kind='morador'`, `active=0` e `approval='pendente'`, mesmo se alguém enviar parâmetros de administrador manualmente. Em Solicitações, o administrador confirma a casa, aprova ou rejeita. A aprovação não exige que ele gerencie todas as visitas depois.

`login` compara o hash de senha; `protect_request` reconsulta a conta em cada requisição. Sessão guarda identificador, versão e token CSRF. `login_required` e verificações de propriedade bloqueiam operações no backend. Alterar senha/dados invalida sessões por incremento de `auth_version`. O limite persistente de login usa contagem por conta e IP (chaves derivadas com hash), oito falhas em cinco minutos.

**Integração:** `g.user` é usado nas rotas, na seleção de dados e no menu. Ocultar menus é apenas apresentação; a segurança é aplicada em cada rota.

**Executar/testar:** cadastrar morador na página inicial, tentar login pendente, aprovar como admin e tentar de novo. A suíte e o navegador verificaram esse percurso e tentativas de enviar perfil privilegiado pelo formulário.

**Como explicar:** “A escolha de uma casa não concede autoridade imediatamente. O administrador valida o vínculo uma vez; depois o morador gerencia suas pessoas dentro desse vínculo.”

### B — Pessoas e casa (`app.py`, `access.py` e `people.html`)

**Finalidade:** permitir a gestão de familiares, visitantes e prestadores pelo morador.

`owner_id` aponta para a conta do morador que criou a pessoa; `unit_id` é obtido da conta responsável no servidor, e não de um campo livre enviado pelo visitante. `require_person` exige propriedade, unidade correspondente e ausência de credenciais de painel no cadastro subordinado. O administrador pode revisar todos os cadastros. Uma pessoa da casa sem login continua sendo uma identidade válida para reconhecimento e acesso.

**Integração:** o mesmo verificador protege edição, foto, exclusão, desativação e liberação. Desativar responsável também impede acesso de suas pessoas na decisão da portaria. Trocar a casa do responsável não move silenciosamente os convidados: a inconsistência bloqueia o acesso até revisão.

**Executar/testar:** usar dois moradores de casas distintas; criar uma visita para cada; tentar abrir a URL do outro. Foram testadas URLs e POSTs de edição, foto, permissão, exclusão e ativação de terceiros, todos bloqueados.

**Como explicar:** “O vínculo é conferido no banco a cada ação. Isso evita que trocar um número na URL permita editar outra pessoa.”

### C — Catálogo e políticas (`database.py`, `access.py`, `condominio.json`)

**Finalidade:** separar infraestrutura do condomínio de dados digitados por moradores.

A lista real deve ser fornecida em JSON; a entrega contém catálogo demonstrativo explícito. A aplicação insere/reencontra casas e áreas sem apagar as antigas. `listed` indica pertencimento ao catálogo atual; itens retirados continuam disponíveis para relações históricas, mas deixam de ser oferecidos nas operações novas. `area_policy` define se um perfil pode utilizar uma área, com ajustes pelo administrador na tela Condomínio.

**Integração:** a seleção da casa usa apenas unidades listadas; as opções de liberação combinam perfil da pessoa, perfil do responsável e área ativa. As políticas são rechecadas na portaria, não só ao salvar a liberação.

**Executar/testar:** tentar inserir `test` como nova área por POST; a rota não cria área por texto livre. Revogar visitante de uma política existente passa a negar as próximas tentativas, inclusive com uma liberação antiga gravada. Esses cenários foram executados.

**Como explicar:** “O catálogo limita as escolhas; a política determina que perfis podem usar cada área. São verificações diferentes.”

### D — Liberações (`access.py`, rota `permissions`)

**Finalidade:** determinar onde e quando uma pessoa vinculada pode entrar.

`save_grants` valida o responsável, a área e o período; atualiza o conjunto de permissões dentro da transação. Visitante e prestador exigem datas. Familiar pode ter opção contínua, implementada com término técnico em 31/12/2099, e pode ser revogado a qualquer momento. Contas principais de moradores aprovados usam a política de morador diretamente.

`authorize` exige área ativa/listada, pessoa ativa/aprovada, casa válida e política de perfil. Para pessoas vinculadas, também exige responsável ativo/aprovado e da mesma unidade, política do responsável e permissão `início <= agora < término`. O administrador ativo tem acesso às áreas ativas/listadas no protótipo.

**Integração:** é chamada após reconhecimento, sem receber nomes fabricados ou confiança simulada. O horário digitado em UTC−3 é armazenado em UTC padronizado. Desconhecidos nunca chegam a uma autorização positiva.

**Executar/testar:** liberar Portaria e testar Academia, término exato, instante anterior ao início, revogação e desativação. A suíte verificou limites de horário e o navegador verificou autorização/negação por área.

**Como explicar:** “Reconhecer identifica um cadastro. Autorizar cruza esse cadastro com área, perfil, responsável e horário. O término limita entradas futuras, sem monitorar a permanência física.”

### E — Uma foto e identificação (`recognition.py` e `camera.js`)

**Finalidade:** substituir o reconhecimento anterior por extração de características com uma única imagem de referência.

Fluxo: captura do navegador ou arquivo → redimensionamento/JPEG → limites de formato/dimensões → YuNet → exatamente um rosto → tamanho mínimo e alinhamento → contraste/nitidez → SFace → vetor normalizado de 128 `float32` → PNG alinhado e vetor no banco.

`FaceEngine.load` usa `Path.read_bytes`, confere SHA-256 dos dois modelos e chama a sobrecarga do OpenCV que recebe buffers. Esse caminho evita depender de APIs nativas de abertura por nomes acentuados. Os modelos são mantidos em memória; uma trava coordena seu uso entre requisições concorrentes do Waitress.

`identify` calcula o produto escalar de vetores normalizados (similaridade de cosseno), ordena candidatos e aplica limiar e margem. O melhor candidato abaixo do limiar é desconhecido; resultados próximos entre duas identidades são ambíguos. Similaridade não é probabilidade nem porcentagem de precisão. Os limiares 0,50/0,08 são iniciais e não foram calibrados para o condomínio.

O cadastro possui chave primária `person_id`: salvar outra foto substitui atomicamente imagem/vetor. Se a nova foto falha, a anterior permanece. A aplicação compara também com outros cadastros e bloqueia semelhança acima do limiar para revisão de duplicidade; isso é uma heurística conservadora, sujeita a falso bloqueio. Não comprova identidade civil.

**Integração:** o módulo retorna vetor ou erro de entrada/configuração. A rota de cadastro grava uma linha; a portaria identifica e chama `authorize`. Imagens de tentativas não são armazenadas. Não há fallback que autorize só porque detectou um rosto.

**Executar/testar:** uma foto no cadastro; depois verificação na portaria. Os modelos reais foram executados tanto no ensaio HTTP quanto no navegador com vídeo simulado. Outra fotografia pública foi rejeitada. Foram verificados caminho acentuado, modelo ausente, vetor inválido e substituição sem perda em falha. Esses resultados não equivalem a testes com sua webcam ou pessoas desconhecidas no condomínio.

**Como explicar:** “YuNet encontra o rosto e pontos de alinhamento. SFace transforma o rosto em um vetor. Comparamos esse vetor às referências e só depois verificamos a autorização.”

### F — Eventos, administração e diagnóstico (`app.py`, `maintenance.py`)

**Finalidade:** registrar decisões e permitir diagnóstico sem apresentar stack traces ao usuário final.

Um evento armazena pessoa opcional, área, operador, resultado, motivo, modelo, similaridade e instante UTC. Se a pessoa não é identificada, a referência pessoal permanece nula. O evento é confirmado antes de retornar autorização. Erros de captura com uma área válida geram tentativa negada; requisições sem autenticação/CSRF ou área válida são erros de requisição. CSV inclui até 10.000 eventos filtrados e protege prefixos que poderiam virar fórmulas.

Histórico/CSV e solicitações são exclusivamente administrativos. Morador vê contagens dos seus cadastros e de pessoas com período vigente; essa contagem não é garantia de acesso, pois outras verificações ainda se aplicam.

O diagnóstico verifica integridade dos modelos e executa inferência sintética, sem chamar isso de precisão. Falhas da aplicação têm referência aleatória no log rotativo local, sem imagens/senhas. `maintenance.import_database` abre a origem somente para leitura, usa backup SQLite para uma cópia temporária, migra, confere referências e só então torna a cópia o banco da v2. Não sobrescreve um destino existente.

**Executar/testar:** testar falha de processamento, consultar log e histórico; importar base v1 de teste e comparar hash da origem, credenciais e histórico. A importação foi testada inclusive quanto à recusa de sobrescrita. Os dados reais de Felipe não foram acessados ou migrados nesta conversa.

**Como explicar:** “A evidência distingue falha técnica, rejeição biométrica e falta de permissão. O banco anterior fica preservado durante a atualização.”

## 5. Requisitos efetivamente implementados

| ID | Requisito | Módulo |
|---|---|---|
| RF01 | Cadastro público de morador com análise inicial | A |
| RF02 | Login/logout e alteração de dados/senha | A |
| RF03 | Gerenciar pessoas vinculadas ao morador | B |
| RF04 | Casas e áreas pré-cadastradas | C |
| RF05 | Políticas por perfil administradas centralmente | C |
| RF06 | Liberações por área e período pelo morador | D |
| RF07 | Capturar, substituir e excluir uma foto por pessoa | E |
| RF08 | Identificar e decidir acesso na portaria | D/E |
| RF09 | Histórico e CSV exclusivos do administrador | F |
| RF10 | Diagnóstico e importação de base anterior | F |
| RNF01 | Backend Python/Flask local e dados relacionais | Todos |
| RNF02 | Interface PT-BR com Flexbox responsivo | Templates/static |
| RNF03 | Hash de senha, sessão, CSRF e autorização no servidor | A/B |
| RNF04 | Atomicidade e integridade referencial | Banco/rotas |
| RNF05 | Falha fechada, sem autorizar por detecção | D/E/F |
| RNF06 | Dados biométricos fora da pasta pública | Banco/E |
| RNF07 | Testes repetíveis e resultados registrados | tests/docs |

## 6. Modelo de dados

O diagrama resumido está em `dados.svg`. `schema.sql` é a definição exata. Principais relações:

| Tabela | Chave / campos essenciais | Relações |
|---|---|---|
| units | id, name único, listed | 1 casa para várias pessoas |
| people | id, identifier único, email único opcional, name, kind, unit_id, owner_id, phone, password_hash, active, approval, auth_version, created_at, reviewed_by, reviewed_at | owner_id e reviewed_by referenciam people; unit_id referencia units |
| areas | id, name único, active, listed, code | Referenciada por política, permissões e eventos |
| area_policy | PK composta area_id/kind, enabled | Perfil elegível a uma área |
| permissions | PK composta person_id/area_id, starts_at, ends_at, created_by | Liberação individual e responsável por salvar |
| face_profiles | PK person_id, image, embedding, model, updated_at, recorded_by, notice_acknowledged | Uma linha/foto por identidade; coletor referencia people |
| access_events | id, person_id opcional, area_id, operator_id, allowed, reason, similarity, algorithm, distance legado, created_at | Identidade conhecida ou nula, área e operador |
| login_attempts | key hash, failures, last_at | Contagem por conta/IP, incluindo contas inexistentes |

Não há classe de domínio Pessoa/Permissão na implementação. Portanto não foi inventado um diagrama de classes de domínio. A classe `FaceEngine` tem estado real (modelos e trava) e as classes `FaceInputError`/`FaceSetupError` distinguem erros; o restante usa funções e registros relacionais. O DER, os casos de uso e o fluxo representam a organização adotada.

### Compatibilidade da base anterior

O esquema v2 usa `PRAGMA user_version=2`. A migração adiciona colunas, mantém IDs, contas, senhas e eventos, padroniza unidades estritamente numéricas quando há correspondência e cria catálogo/políticas. Nenhum e-mail é enviado. As antigas tabelas `requests` e `face_samples`, quando existentes, ficam como legado: solicitações antigas não alimentam a nova análise de contas; amostras LBPH são removidas da base ativa após backup e exigem nova foto. O histórico antigo preserva o campo `distance`; eventos novos usam `similarity` e `algorithm`, sem reinterpretar a distância LBPH como SFace.

Os nomes exibidos nos eventos vêm dos cadastros atuais; não há fotografia imutável de todos os dados pessoais por evento. O sistema não pretende ser uma trilha de auditoria forense completa.

## 7. Recursos e custos

| Recurso | Utilização | Custo medido nesta entrega |
|---|---|---|
| Notebook/desktop e webcam | Captura, servidor e banco | Não informado |
| Python, Flask, OpenCV, NumPy, SQLite, Waitress | Execução local | Nenhuma compra de licença foi registrada; não há total de custo medido |
| Modelos YuNet/SFace incluídos | Inferência facial em CPU | Sem contratação de API nesta arquitetura |
| Internet | Instalação das dependências | Não medido |
| Energia/armazenamento | Operação e dados locais | Não medido |
| Desenvolvimento/revisão/ensaios de Felipe | Esforço acadêmico | Horas não apontadas |
| Portão, relé, hospedagem | Não utilizados | Não aplicável ao escopo implementado |

O ZIP inclui aproximadamente 39 MB de pesos antes da compressão; é maior que a primeira versão por esse motivo. Não há comparação de preço ou desempenho com CondoMob/Control iD. Registre equipamentos reais, horas e despesas com comprovantes antes de calcular custos.

## 8. Dependências, modelos e autoria

Dependências diretas: Flask 3.1.2, Werkzeug 3.1.9, OpenCV contrib headless 4.12.0.88, NumPy 2.2.6 e Waitress 3.0.2. SQLite vem com Python. Jinja, Click, Blinker, ItsDangerous e MarkupSafe são transitivas do Flask/Werkzeug. O pacote contrib foi mantido para continuidade da distribuição OpenCV; a implementação nova utiliza FaceDetectorYN/FaceRecognizerSF, não `cv2.face.LBPHFaceRecognizer`.

`models/manifest.json` registra URLs, tamanhos e SHA-256 dos arquivos obtidos do OpenCV Zoo. As licenças fornecidas pelos diretórios de YuNet e SFace estão incluídas, sem remover avisos. O autor da aplicação não treinou nem criou esses modelos. A adequação de dados/biometria ao uso real exige avaliação própria; não é declarada conformidade integral com LGPD.

Fontes técnicas:

- API e exemplo oficial YuNet/SFace: https://docs.opencv.org/doc/doxygen/html/d0/dd4/tutorial_dnn_face.html
- Sobrecarga por buffer de FaceRecognizerSF: https://docs.opencv.org/doc/doxygen/html/da/d09/classcv_1_1FaceRecognizerSF.html
- SFace no OpenCV Zoo: https://github.com/opencv/opencv_zoo/tree/main/models/face_recognition_sface
- YuNet no OpenCV Zoo: https://github.com/opencv/opencv_zoo/tree/main/models/face_detection_yunet
- Flask e SQLite: https://flask.palletsprojects.com/en/stable/tutorial/database/
- Imagens públicas de ensaio: https://scikit-image.org/docs/0.25.x/api/skimage.data.html

Modelos pré-treinados, bibliotecas, assistência de IA e a contribuição de integração devem ser distinguidos na apresentação acadêmica.

## 9. O que permanece fora do escopo

Sem prova de vida, saída/permanência física, portão real, recuperação de senha por e-mail, multi-condomínio, SaaS, reconhecimento contínuo, alertas externos, criptografia do banco, retenção automática, aferição de precisão ou benchmark de carga. A operação preparada é local (`127.0.0.1`) e supervisionada. Não expor à internet alterando apenas o endereço de escuta.

Uma foto pode ser insuficiente para variações grandes de ângulo/iluminação. Se a pessoa legítima for rejeitada, registre a falha, ajuste a captura e faça ensaios independentes. Não afrouxe limiares sem avaliar também falsos aceites.
