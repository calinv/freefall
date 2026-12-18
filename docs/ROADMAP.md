# Freefall · plan consolidat

[Arhitectură și decizii](architecture/README.md) · Ramura locală `feature/personal-agent-core` · 18 decembrie 2026

Obiectivul principal este controlul unui desktop Linux prin text sau voce. Agentul trebuie să poată urmări un obiectiv cu mai mulți pași într-o aplicație necunoscută. Scenariile autonome reutilizează aceeași execuție și adaugă condiții de succes independente. Prima platformă de referință este KDE Plasma 6. Pentru web începem cu Firefox.

## Stadiu și criterii de acceptare

| Etapă | Stare | Ce verificăm |
| --- | --- | --- |
| 0. Conservarea implementării și planul comun | Realizată local | Codul existent se poate recupera din Git. Planurile inițiale sunt păstrate ca referințe. |
| 1. [Starea comună a cererii](architecture/agent-core.md) | Prima integrare | Cererile vizuale simple, planurile Hermes și controlul privat prin accesibilitate păstrează un buget per cerere și cer observații proaspete. Urmează integrarea scurtăturilor directe și a originii cererii. |
| 2. [Capabilități și adaptoare](architecture/capabilities.md) | Prima integrare Linux | Interfața descoperă operațiile adaptorului la actualizare. KWin le reverifică la execuție. Adaptorul simulat acoperă listarea fără activare, pierderea controlului și lipsa verificării punctelor. |
| 3. [Reguli generale de execuție](architecture/execution.md) | Prima curățenie încheiată | Brain nu recunoaște pictograme de player și nu conține pași speciali pentru redare, taburi sau căutare în promptul general. Urmează verificarea pe două aplicații reale și o probă negativă cu stare ambiguă. |
| 4. [Verificare hibridă](architecture/verification.md) | Disponibilă opțional în desktop | Verificăm apariția unui text exact într-o fereastră fixată. Testul GTK în Xvfb include un clic pe fundal fără efect, unul pe buton și o a doua aplicație care trebuie să rămână neatinsă. |
| 5. [Autonomie și replanificare](architecture/planning.md) | Plan inițial disponibil | Agentul revizuiește numai pașii rămași după un blocaj. Testăm că nu retrimite operații incerte și nu resetează bugetul. |
| 6. [Scenarii](architecture/scenarios.md) | Prototip pe ramură separată | Recuperăm selectiv parserul v1, adaptorul Firefox și rapoartele. O așteptare falsă trebuie să producă eșec chiar dacă modelul declară succes. |
| 7. [Izolare](architecture/security.md) și teste web | De implementat | Repetăm de zece ori același scenariu pe date resetate, fără input pe desktopul personal. |
| 8. Alte platforme | De evaluat | Verificăm altă distribuție Linux și alt mediu desktop. Prioritizăm JavaFX, Windows sau macOS în funcție de aplicațiile țintă. |
| 9. Evaluare comparativă | Continuă | Înregistrăm reușite independente, intervenții, erori de finalizare, repetări și timp, în condiții comparabile. |

## Următorul pas tehnic

Măsurăm pe KDE Wayland cât de des coincid titlul și geometria AT-SPI cu fereastra selectată în Firefox și într-o aplicație nativă. Verificăm separat scalările diferite, schimbarea titlului și pierderea focusului. Urmează integrarea rezultatului local în progresul planului, fără trimiterea arborelui către model. O verificare neconcludentă nu trebuie să provoace repetarea acțiunii.

## Verificări reproductibile

Cu dependențele Linux pentru GTK, Xvfb și accesibilitate instalate, următoarele teste acoperă adaptorul, verificarea locală și clicurile într-un ecran virtual. Scriptul pornește aplicațiile de test pe o magistrală D-Bus separată. Variabila `FREEFALL_PYTHON` activează și proba cu Brain și un model simulat.

```bash
.venv/bin/python -m pytest -q tests/test_window_system.py tests/test_kwin_windows.py tests/test_desktop_bridge.py tests/test_linux_console.py
cargo test --locked --manifest-path clients/Cargo.toml -p freefall-desktop -p freefall-linux --features pipewire
env -u WAYLAND_DISPLAY -u AT_SPI_BUS_ADDRESS GDK_BACKEND=x11 XDG_SESSION_TYPE=x11 FREEFALL_PYTHON="$PWD/.venv/bin/python" clients/linux/scripts/e2e.sh
```

Cu mediul Freefall instalat, din rădăcina repository-ului, testele de bază rulează fără model extern.

```bash
.venv/bin/python -m pytest -q tests/test_task_execution.py tests/test_interactive_agent.py tests/test_visual_plan.py tests/test_qwen_tools.py tests/test_protocol_spec.py
```

Pentru testul integrat cu Hermes, instalarea locală este descrisă în [documentația clientului](../clients/README.md#optional-hermes-planner). Testul folosește un client simulat și imagini sintetice. Modelele permise în această comparație sunt Qwen3-VL 8B și 30B prin Ollama local. Folosim un singur model pentru ambele roluri. Testul se omite când alt model este deja rezident. Nu pornim două suite de inferență în paralel.

```bash
FREEFALL_TEST_OLLAMA=1 FREEFALL_TEST_QWEN_SIZE=8b .venv/bin/python -m pytest -o addopts="" -q tests/test_ollama_visual_live.py -k hermes --durations=5
```

După eliminarea regulilor speciale, Qwen3-VL 8B cu Hermes a trecut 5 din 5 secvențe de câte trei selecții, cu o durată mediană de 5,93 s per scenariu. Simulatorul a verificat ordinea și poziția clicurilor, precum și raportarea progresului. Această probă nu măsoară controlul real al unui player sau al unui browser. Datele anterioare cu 30B sunt în [planul experimental](plan-freefall-hermes.md).
