# Plan de implementare pentru Freefall, Qwen și Hermes

> Document istoric al prototipului cu 30B. Pentru configurația curentă consultă [planul consolidat](ROADMAP.md) și [arhitectura](architecture/README.md). În prezent, profilul Qwen 8B folosește același model pentru Hermes și capturi. Regulile speciale pentru redare au fost eliminate.


Obiectivul este să poți descrie o singură dată, în scris sau vocal, ce vrei să obții într-o aplicație. Freefall acționează pe interfața vizibilă și îți arată progresul. Începem pe Linux cu Firefox, păstrând aceeași cale pentru aplicațiile native.

## Arhitectura aleasă

Clientul Rust păstrează autorizarea, monitorul, fereastra, bugetul per cerere și oprirea de urgență. Brain rămâne singurul care propune comenzi clientului. După o acțiune, Brain așteaptă confirmarea clientului și o captură nouă înainte să decidă ce face mai departe.

Cu Hermes activ, Brain cere un plan prin MCP pe intrarea și ieșirea standard ale unui proces local temporar. Hermes primește obiectivul și limita de acțiuni. Folosește Qwen 30B prin Ollama local. Nu primește capturi, acces la mouse, tastatură, terminal sau la serverul MCP general Freefall. Brain păstrează cererea originală și tratează planul ca sugestie. Planificarea și pașii împart același termen de execuție. Bugetul de acțiuni nu se reînnoiește între pași.

## Etape și criterii de acceptare

1. **Qwen în Brain**. Folosim un instrument cu o singură comandă pe tură vizuală. Respingem apelurile multiple, trunchiate sau ambigue înainte de orice efect. Păstrăm compatibilitatea cu ceilalți provideri și posibilitatea de a dezactiva instrumentul.
2. **Hermes opțional**. Instalare separată și reproductibilă. Plan de maximum opt obiective observabile. La eroare de planificare, cererea se oprește înainte de a trimite comenzi, iar sesiunea rămâne utilizabilă.
3. **Execuție și progres**. Brain urmărește obiectivul curent și cere modelului dovezi vizuale înainte să treacă la următorul. Un click acceptat nu confirmă rezultatul. Clientul afișează planul și progresul. Verificăm anularea, lipsa unui cadru nou, o limită epuizată și finalizarea prematură.
4. **Evaluare comparativă**. Rulăm aceleași scenarii cu Qwen fără instrumente, Qwen cu instrumente, Hermes cu Qwen și Codex ca referință. Păstrăm rezoluția, starea inițială, bugetele și permisiunile. Măsurăm succesul fără ajutor, finalizările false, acțiunile repetate, durata și intervențiile.
5. **Decizie după măsurători**. Dacă planurile statice nu ajung, evaluăm replanificarea la blocaj cu un rezumat minim al progresului. Memoria persistentă și procedurile reutilizabile rămân opțiuni separate.

## Scenarii de validare

| Scenariu | Ce trebuie observat |
| --- | --- |
| Taburi în ordine | Fiecare tab devine activ în ordinea cerută, fără reveniri accidentale |
| Firefox și Google | Se deschide un tab, se încarcă Google și apar rezultatele pentru comparația Tesla și BYD |
| Spotify | După pauză apare controlul de redare, fără al doilea click |
| Aplicație web de test | Cu date de test, autentificarea reușește și modificarea persistă după reîncărcare |
| Oprire și recuperare | Un task blocat se oprește fără să compromită sesiunea. Oprirea de urgență întrerupe controlul |

Separăm testele sintetice de rezultatele obținute pe desktop. Un pas raportat de model se verifică independent la evaluare.

## Stadiu la 18 decembrie 2026

Etapele 1–3 sunt implementate în ramura `feature/linux-voice-control`. Pentru etapa 4 am rulat comparația locală cu Ollama. Verificarea pe desktopul KDE și comparația cu Codex pe aceleași scenarii rămân deschise.

### Cum se activează

Din rădăcina proiectului, `scripts/install-hermes.sh` instalează versiunea din arhiva oficială Hermes v1.0.7 în `.scratch/hermes-venv`. Este nevoie de `uv`, `unzip`, `sha256sum`, `curl` și de modelul `qwen3-vl:30b-a3b-instruct` în Ollama local. Instalarea trebuie făcută o singură dată pe acest calculator.

Pornește `clients/linux/scripts/desktop.sh`. Înainte de autorizare, alege modelul vizual și bifează **Planificator local Hermes** pentru un plan explicit. Opțiunea revine la starea dezactivată după închiderea sesiunii. Pentru Qwen3-VL, apelarea instrumentului `freefall_command` este activă implicit, inclusiv fără Hermes. Pentru comparația cu răspunsul text pornește aplicația cu `FREEFALL_QWEN_TOOLS=0`.

Hermes planifică o dată per cerere vizuală eligibilă. Comenzile directe, schimbarea locală a ferestrei, navigarea cu adresă explicită gestionată de Brain, deplasarea simplă a cursorului și cererea simplă de pauză își păstrează traseul dedicat. Pentru celelalte cereri vizuale, inclusiv cele scurte, bifarea opțiunii cere un plan. Dacă alegi Codex ca model vizual, acesta primește și pasul curent pe lângă cerere și captură.

### Comparație locală reproductibilă

Din rădăcina proiectului, cu mediile instalate și Ollama pornit, rulează

```bash
FREEFALL_TEST_OLLAMA=1 FREEFALL_TEST_QWEN_SIZE=30b .venv/bin/python -m pytest -o addopts="" -q tests/test_ollama_visual_live.py --durations=15
```

Testul folosește un client WebSocket simulat, Brain real și Qwen3-VL 30B. Aplicația simulată afișează șapte taburi desenate în memorie la 960 × 480. Testul verifică ordinea a trei clicuri, coordonatele, finalizarea în limita autorizată și progresul raportat pentru fiecare pas Hermes. Nu capturează desktopul și nu trimite evenimente sistemului de operare.

| Configurație | Scenarii reușite în ultima rulare | Durată mediană per scenariu |
| --- | ---: | ---: |
| Qwen text | 5/5 | 1,00 s |
| Qwen cu instrument | 5/5 | 1,04 s |
| Hermes și Qwen cu instrument | 5/5 | 4,87 s |

La prima comparație completă, o cerere cu instrument s-a oprit după trei clicuri corecte din cauza răspunsului final nevalid. Brain reîncearcă acum o singură dată o tură neinterpretabilă în care nu s-a transmis nicio comandă. Rezultatele de mai sus includ pornirea procesului Hermes și verificările intermediare. Cinci secvențe simple nu pot stabili dacă Hermes ajută la sarcini complexe. Progresul din interfață se bazează pe evaluarea modelului vizual. Brain verifică numărul pasului și formatul observației, iar în acest test simulatorul verifică separat rezultatul.
