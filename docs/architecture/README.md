# Arhitectura Freefall pentru agentul personal

**Direcție aprobată · 18 decembrie 2026** · [Ordinea implementării](../ROADMAP.md)

Freefall este în primul rând un agent personal pentru Linux. Utilizatorul îi poate da o comandă scurtă sau un obiectiv cu mai mulți pași, în scris ori prin voce. Același agent poate executa scenarii repetabile și poate raporta ce a verificat. Prima configurație de referință este KDE Plasma 6 cu Firefox.

Acest document descrie arhitectura țintă a forkului. [Stadiul implementării](../ROADMAP.md) separă ce există în cod de ce propunem. Planul consolidează [experimentele cu Qwen și Hermes](../plan-freefall-hermes.md) și [propunerea pentru nucleul comun și scenarii](../plan-nucleu-comun-scenarii.md). Cele două documente rămân referințe pentru rezultate și alternative.

## Un singur nucleu, trei moduri de utilizare

| Mod | Cine stabilește pașii | Ce înseamnă finalizarea |
| --- | --- | --- |
| Interactiv | Utilizatorul cere o acțiune. Scurtăturile exacte pot evita modelul. | Agentul comunică rezultatul observat sau ce a rămas incert. |
| Autonom | Utilizatorul dă obiectivul. Motorul ales decide următoarea acțiune pe baza observației curente. | Agentul raportează progresul, dovezile și eventualele blocaje. |
| Scenariu | Autorul fixează pașii și rezultatele așteptate. Agentul alege cum să atingă fiecare obiectiv. | Verificările independente determină verdictul. |

Modul de utilizare, metoda de control și mediul sunt alegeri separate. Un obiectiv autonom poate rula pe desktopul personal cu confirmări. Un test se poate executa exclusiv vizual într-un mediu izolat. O cerere vocală nu trebuie serializată în YAML.

```mermaid
flowchart TD
    UI[Desktop · text sau voce] --> R[Cerere]
    CLI[CLI · MCP · scenariu] --> R
    R --> O[Brain · sesiune și captură]
    O -->|nativ| N[Freefall · decizie vizuală]
    O -->|agent| H[Hermes Agent · conversație cu Qwen sau Codex]
    N --> G[Brain · politică și buget]
    H --> G
    G -->|permis| X[Executor autorizat]
    G -->|refuz| B[Blocaj sau confirmare]
    X --> V[Observație nouă și verificări]
    V -->|mai este de lucru| O
    V --> T[Progres și raport]
```

## Decizii de proiectare

- [Nucleul](agent-core.md) păstrează obiectivul original și starea execuției. Clientul local controlează accesul la dispozitive.
- [Motorul de control vizual](planning.md) se alege înainte de autorizare. Freefall nativ este implicit. Ambele motoare acceptă Qwen3-VL local și Codex prin ChatGPT.
- [Capabilitățile](capabilities.md) descriu ce poate face sesiunea pe sistemul actual. Nucleul nu presupune că orice Linux are KWin.
- [Execuția](execution.md) poate combina metode diferite de observare, acțiune și verificare. Controlul vizual rămâne selectabil explicit.
- [Verificarea](verification.md) separă confirmarea trimiterii unei comenzi de dovada rezultatului.
- [Siguranța](security.md) se aplică inclusiv comenzilor directe și scenariilor. Permisiunile provin din sesiunea autorizată.
- [Scenariile](scenarios.md) folosesc aceeași buclă și adaugă condiții explicite, izolare și rapoarte.

## Ce putem porta

Păstrăm modelul existent din [monorepo](../../clients/MONOREPO.md) cu un Brain Python și clienți care implementează același [protocol](../../protocol/README.md). Pe macOS putem extinde clientul Swift, iar pe Windows clientul Rust. Interfața desktop KDE poate evolua separat. Portarea nucleului nu impune o singură tehnologie de interfață grafică.

Pentru o distribuție Linux nouă verificăm întâi dependențele și instalarea. Pentru alt mediu desktop verificăm separat captura, inputul, oprirea, accesibilitatea și gestionarea ferestrelor. O platformă poate oferi doar o parte dintre funcții. [Matricea de portabilitate](capabilities.md) stabilește când putem declara o funcție disponibilă.
