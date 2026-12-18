# Freefall · plan consolidat

[Arhitectură și decizii](architecture/README.md) · Ramura locală `feature/personal-agent-core` · 18 decembrie 2026

Obiectivul principal este controlul unui desktop Linux prin text sau voce. Agentul trebuie să poată urmări un obiectiv cu mai mulți pași într-o aplicație necunoscută. Scenariile autonome reutilizează aceeași execuție și adaugă condiții de succes independente. Prima platformă de referință este KDE Plasma 6. Pentru web începem cu Firefox.

După fiecare două componente facem un [review comun](architecture/reviews.md) înainte de a începe următoarea pereche. Verificăm împreună comportamentul la succes, refuz, întrerupere și pierderea țintei.

## Stadiu și criterii de acceptare

| Etapă | Stare | Ce verificăm |
| --- | --- | --- |
| 0. Conservarea implementării și planul comun | Realizată local | Codul existent se poate recupera din Git. Planurile inițiale sunt păstrate ca referințe. |
| 1. [Starea comună a cererii](architecture/agent-core.md) | Prima integrare | Freefall nativ, Hermes Agent și controlul privat prin accesibilitate păstrează un buget per cerere și cer observații proaspete. Urmează integrarea scurtăturilor directe și a originii cererii. |
| 2. [Capabilități și adaptoare](architecture/capabilities.md) | Prima integrare Linux | Interfața descoperă operațiile adaptorului la actualizare. KWin le reverifică la execuție. Adaptorul simulat acoperă listarea fără activare, pierderea controlului și lipsa verificării punctelor. |
| 3. [Reguli generale de execuție](architecture/execution.md) | Prima curățenie încheiată | Brain nu recunoaște pictograme de player și nu conține pași speciali pentru redare, taburi sau căutare în promptul general. Urmează verificarea pe două aplicații reale și o probă negativă cu stare ambiguă. |
| 4. [Verificare hibridă](architecture/verification.md) | Disponibilă opțional în desktop | Brain condiționează finalizarea ultimei etape de apariția textului cerut într-o fereastră fixată, când opțiunea este activă. Testul GTK în Xvfb include un clic pe fundal fără efect, unul pe buton și o a doua aplicație care trebuie să rămână neatinsă. |
| 5. [Control vizual](architecture/planning.md) | Două motoare | Freefall nativ este implicit. Hermes Agent folosește Qwen3-VL local și decide următoarea acțiune după fiecare rezultat. Brain aplică bugetul cererii. |
| 6. [Scenarii](architecture/scenarios.md) | Prototip pe ramură separată | Recuperăm selectiv parserul v1, adaptorul Firefox și rapoartele. O așteptare falsă trebuie să producă eșec chiar dacă modelul declară succes. |
| 7. [Izolare](architecture/security.md) și teste web | De implementat | Repetăm de zece ori același scenariu pe date resetate, fără input pe desktopul personal. |
| 8. Alte platforme | De evaluat | Verificăm altă distribuție Linux și alt mediu desktop. Prioritizăm JavaFX, Windows sau macOS în funcție de aplicațiile țintă. |
| 9. Evaluare comparativă | Continuă | Înregistrăm reușite independente, intervenții, erori de finalizare, repetări și timp, în condiții comparabile. |

## Momentul pentru probe pe desktop

[Testează Firefox și Spotify pe KDE](test-desktop-kde.md) înainte de extinderea scenariilor. Urmărim precizia pe fiecare monitor, păstrarea sesiunii, evitarea unui clic inutil, concordanța dintre verdict și rezultat și disponibilitatea geometriei AT-SPI pe Wayland.

## Verificări reproductibile

Cu dependențele Linux pentru GTK, Xvfb și accesibilitate instalate, următoarele teste acoperă adaptorul, verificarea locală și clicurile într-un ecran virtual. Scriptul pornește aplicațiile de test pe o magistrală D-Bus separată. Variabila `FREEFALL_PYTHON` activează și proba cu Brain și un model simulat.

```bash
.venv/bin/python -m pytest -q tests/test_window_system.py tests/test_kwin_windows.py tests/test_desktop_bridge.py tests/test_linux_console.py
cargo test --locked --manifest-path clients/Cargo.toml -p freefall-desktop -p freefall-linux --features pipewire
env -u WAYLAND_DISPLAY -u AT_SPI_BUS_ADDRESS GDK_BACKEND=x11 XDG_SESSION_TYPE=x11 FREEFALL_PYTHON="$PWD/.venv/bin/python" clients/linux/scripts/e2e.sh
```

Cu mediul Freefall instalat, din rădăcina repository-ului, testele de bază rulează fără model extern.

```bash
.venv/bin/python -m pytest -q tests/test_task_execution.py tests/test_interactive_agent.py tests/test_agent_session.py tests/test_hermes_runtime.py tests/test_hermes_transport.py tests/test_visual_verification.py tests/test_qwen_tools.py tests/test_protocol_spec.py
```

După [instalarea Hermes Agent](../clients/README.md#hermes-agent), pornește Ollama cu profilul Qwen3-VL 8B disponibil local. Testele folosesc un client simulat cu imagini sintetice. Un test trimite două cereri în aceeași sesiune. Celălalt cere două clicuri într-o singură conversație, iar al doilea buton apare abia după primul clic. Probele se omit dacă alt model este deja încărcat. Rulează o singură suită de inferență la un moment dat.

```bash
FREEFALL_TEST_OLLAMA=1 FREEFALL_TEST_QWEN_SIZE=8b .venv/bin/python -m pytest -o addopts="" -q tests/test_ollama_visual_live.py -k hermes_agent --durations=5
```

[Rezultatele istorice](plan-freefall-hermes.md) descriu prototipul retras. Pentru a compara motoarele actuale, verifică efectul în aplicație, repetările, durata și intervențiile necesare.
