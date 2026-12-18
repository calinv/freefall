# Scenarii autonome

[Arhitectură](README.md) · [Verificări](verification.md) · [Autorizare](security.md)

Scenariile sunt o interfață opțională pentru același agent. Comenzile interactive rămân disponibile fără fișiere YAML. Un scenariu poate conține pași exacți sau obiective descrise în limbaj natural, fiecare cu rezultate verificabile.

## Compatibilitate

Ramura separată `feature/scenario-runner`, commit `02273f5`, conține un parser v1 cu operațiile `click`, `fill` și `expect`, un adaptor Firefox pentru aplicații de test locale și rapoarte. Aceste componente nu sunt încă integrate pe ramura principală de dezvoltare a agentului. Vom recupera selectiv codul și testele. Păstrăm semantica v1 și refuzăm versiunile necunoscute înainte să lansăm aplicația.

## Exemplu de format v2 propus

Exemplul descrie ținta de implementare. Încă nu poate fi rulat din această ramură.

```yaml
version: 2
name: Verificarea unui contor
target:
  kind: web
  browser: firefox
  fixture: counter
execution:
  environment: sandbox
  strategy: hybrid
budget:
  actions: 4
  minutes: 1
steps:
  - do: Mărește valoarea cu o unitate
    expect:
      - element: {role: status, text: "1"}
  - do: Revino la valoarea inițială
    expect:
      - element: {role: status, text: "0"}
```

Mediul fixează valoarea inițială la zero înaintea rulării. Agentul alege acțiunile din pasul curent. Verificatorul citește rezultatul pe o observație nouă. O replanificare nu poate schimba așteptările, reseta bugetul ori sări peste un pas. La final raportăm și cazurile în care nu s-a putut stabili rezultatul.

Primul test negativ va înlocui valoarea așteptată cu una imposibilă. Raportul trebuie să indice eșecul chiar dacă modelul declară succes. Ulterior extindem aceleași reguli la aplicații native și, dacă accesibilitatea aplicației testate este insuficientă, evaluăm separat o punte JavaFX.
