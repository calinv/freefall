# Freefall · plan consolidat

[Arhitectură și decizii](architecture/README.md) · Ramura locală `feature/personal-agent-core` · 18 decembrie 2026

Obiectivul principal este controlul unui desktop Linux prin text sau voce. Agentul trebuie să poată urmări un obiectiv cu mai mulți pași într-o aplicație necunoscută. Scenariile autonome reutilizează aceeași execuție și adaugă condiții de succes independente. Prima platformă de referință este KDE Plasma 6. Pentru web începem cu Firefox.

## Stadiu și criterii de acceptare

| Etapă | Stare | Ce verificăm |
| --- | --- | --- |
| 0. Conservarea implementării și planul comun | Realizată local | Codul existent se poate recupera din Git. Planurile inițiale sunt păstrate ca referințe. |
| 1. [Starea comună a cererii](architecture/agent-core.md) | Prima integrare | Cererile vizuale simple, planurile Hermes și controlul privat prin accesibilitate păstrează un buget per cerere și cer observații proaspete. Urmează integrarea scurtăturilor directe și a originii cererii. |
| 2. [Capabilități și adaptoare](architecture/capabilities.md) | Începută | Numai clienții care anunță suport primesc progresul planului. Urmează separarea KWin de interfața desktop, cu teste pentru funcții absente. |
| 3. [Reguli generale de execuție](architecture/execution.md) | Prima curățenie încheiată | Brain nu recunoaște pictograme de player și nu conține pași speciali pentru redare, taburi sau căutare în promptul general. Urmează verificarea pe două aplicații reale și o probă negativă cu stare ambiguă. |
| 4. [Verificare hibridă](architecture/verification.md) | De implementat | Legăm observațiile AT-SPI și imaginea de aceeași fereastră, cu permisiune explicită. Un clic acceptat fără efect nu trece verificarea. |
| 5. [Autonomie și replanificare](architecture/planning.md) | Plan inițial disponibil | Agentul revizuiește numai pașii rămași după un blocaj. Testăm că nu retrimite operații incerte și nu resetează bugetul. |
| 6. [Scenarii](architecture/scenarios.md) | Prototip pe ramură separată | Recuperăm selectiv parserul v1, adaptorul Firefox și rapoartele. O așteptare falsă trebuie să producă eșec chiar dacă modelul declară succes. |
| 7. [Izolare](architecture/security.md) și teste web | De implementat | Repetăm de zece ori același scenariu pe date resetate, fără input pe desktopul personal. |
| 8. Alte platforme | De evaluat | Verificăm altă distribuție Linux și alt mediu desktop. Prioritizăm JavaFX, Windows sau macOS în funcție de aplicațiile țintă. |
| 9. Evaluare comparativă | Continuă | Înregistrăm reușite independente, intervenții, erori de finalizare, repetări și timp, în condiții comparabile. |

## Următorul pas tehnic

Separăm alegerea țintei de KWin. Verificăm cu un adaptor simulat că absența funcției de activare a ferestrelor nu produce un clic într-o altă fereastră. Apoi măsurăm pe KDE cât de des se pot lega un element AT-SPI și o captură de aceeași țintă. Controlul exclusiv vizual trebuie să rămână disponibil când utilizatorul îl alege și ținta poate fi validată.

## Verificări reproductibile

Cu mediul Freefall instalat, din rădăcina repository-ului, testele de bază rulează fără model extern.

```bash
.venv/bin/python -m pytest -q tests/test_task_execution.py tests/test_interactive_agent.py tests/test_visual_plan.py tests/test_qwen_tools.py tests/test_protocol_spec.py
```

Pentru testul integrat cu Hermes, instalarea locală este descrisă în [documentația clientului](../clients/README.md#optional-hermes-planner). Testul folosește un client simulat și imagini sintetice. Modelele permise în această comparație sunt Qwen3-VL 8B și 30B prin Ollama local. Folosim un singur model pentru ambele roluri. Testul se omite când alt model este deja rezident. Nu pornim două suite de inferență în paralel.

```bash
FREEFALL_TEST_OLLAMA=1 FREEFALL_TEST_QWEN_SIZE=8b .venv/bin/python -m pytest -o addopts="" -q tests/test_ollama_visual_live.py -k hermes --durations=5
```

După eliminarea regulilor speciale, Qwen3-VL 8B cu Hermes a trecut 5 din 5 secvențe de câte trei selecții, cu o durată mediană de 5,93 s per scenariu. Simulatorul a verificat ordinea și poziția clicurilor, precum și raportarea progresului. Această probă nu măsoară controlul real al unui player sau al unui browser. Datele anterioare cu 30B sunt în [planul experimental](plan-freefall-hermes.md).
