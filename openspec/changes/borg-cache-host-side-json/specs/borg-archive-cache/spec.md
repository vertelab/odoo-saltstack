## Purpose

Beskriver Borg-arkivcachen: vilka arkiv mäts och var, när en arkivsiffra är
ett mått respektive en uppskattning, hur återstoden rapporteras, och att
cachen speglar den arkivuppsättning som faktiskt finns i repositoryt.

## ADDED Requirements

### Requirement: Mätningen sker på repositoryts värd

Kostnaden för att mäta ett arkiv (`borg info --json <repo>::<arkiv>`, ungefär
17 s och ett exklusivt cachelås) SHALL ligga på den maskin som har repositoryt
lokalt, i ett jobb som kan köras om från början utan att påverka Odoo.

Övriga anropare SHALL läsa ett redan mätt värde; ingen Odoo-task SHALL själv
anropa `borg info` per arkiv.

#### Scenario: Ett nytt arkiv dyker upp

- **WHEN** ett nytt arkiv finns i repositoryt och saknas i cachen
- **THEN** SHALL värdjobbet mäta det inom sin budget
- **AND** SHALL siffran bli tillgänglig för läsning utan ny mätning

#### Scenario: Läsning orsakar ingen mätning

- **WHEN** en mätinsamling läser arkivsiffrorna
- **THEN** SHALL läsningen ske ur cachen
- **AND** SHALL inget `borg info`-anrop mot enskilt arkiv ske

#### Scenario: Budgeten tar slut

- **WHEN** värdjobbet når sin tids- eller antalsbudget
- **THEN** SHALL det spara cachen atomiskt och avsluta
- **AND** SHALL nästa körning fortsätta med de arkiv som ännu inte är mätta

### Requirement: Cachen speglar den aktuella arkivuppsättningen

Varje körning SHALL läsa den aktuella arkivlistan från repositoryt och
gallra cachen på arkiv som inte längre finns där. Ett bortprunat arkiv
SHALL inte längre ingå i någon aggregerad summa.

#### Scenario: Retention har tagit bort ett arkiv

- **WHEN** ett arkiv har prunats bort ur repositoryt
- **THEN** SHALL arkivet saknas i nästa körnings aggregerade summa
- **AND** SHALL dess storlek inte längre räknas till den container eller
  volym det tillhörde

#### Scenario: Arkivlistan kan inte läsas

- **WHEN** `borg list` misslyckas för ett repository
- **THEN** SHALL cachen för det repositoryt lämnas oförändrad
- **AND** SHALL felet rapporteras — en misslyckad läsning SHALL inte tolkas
  som att repositoryt saknar arkiv

### Requirement: Alla arkivnamn klassificeras

Arkivnamn SHALL mappas till `(värd, kategori, subjekt, tidsstämpel)` även när
tidsstämpeln inte skrivs på ISO-form (t.ex. `-FINAL-`). Ett namn som inte
går att mappa SHALL räknas och rapporteras, inte tyst hoppas över.

#### Scenario: Arkivnamn utan ISO-tidsstämpel

- **WHEN** ett arkiv heter `…-containers-adminsystem-FINAL-2026-12-08`
- **THEN** SHALL det ingå i cachen med sin kategori och sitt subjekt
- **AND** SHALL det inte försvinna ur statistiken

#### Scenario: Arkivnamn som inte kan mappas

- **WHEN** ett arkivnamn inte matchar någon känd form
- **THEN** SHALL antalet omappade namn redovisas i körningens resultat

### Requirement: Återstoden rapporteras sant

Körningens resultat SHALL innehålla antalet arkiv som fortfarande saknar en
mätning. När uppgiften inte kan beräknas (t.ex. för att arkivlistan inte gick
att läsa) SHALL fältet utelämnas — inte rapporteras som noll.

#### Scenario: Halva repositoryt är omätt

- **WHEN** repositoryt innehåller 1240 arkiv och 1200 är mätta
- **THEN** SHALL resultatet innehålla mätt antal och återstod 40

#### Scenario: Arkivlistan kunde inte läsas

- **WHEN** värdlistningen misslyckas
- **THEN** SHALL resultatet innehålla ett fel
- **AND** SHALL återstod inte anges som 0

### Requirement: En arkivsiffra är mätt eller uttryckligen uppskattad

Varje arkivrad SHALL bära sitt mätläge. En arkivsiffra som kommer ur cachen
SHALL vara `measured`. En siffra som är en delning av repositorytoten SHALL
vara `estimated`, och en uppskattning SHALL aldrig presenteras som en mätning.

#### Scenario: Arkivet är mätt

- **WHEN** arkivet finns i cachen med uppmätta stats
- **THEN** SHALL raden ha mätdatum från mätningen och läget `measured`

#### Scenario: Arkivet saknas i cachen

- **WHEN** arkivet ännu inte är mätt
- **THEN** SHALL raden vara `estimated`
- **AND** SHALL den aggregerade summan för subjektet räknas som delvis
  uppskattad

### Requirement: Cachen konsumeras av samma väg oavsett anropare

De arkivsiffror som visas i lagringsmätningarna och de som visas i
sammanställningen för en container SHALL komma från **en** cache. Det ska
inte finnas parallella arkivcachar med olika innehåll.

#### Scenario: Två containers på samma värd

- **WHEN** mätningar görs för två containrar vars arkiv ligger i samma repository
- **THEN** SHALL båda läsa samma arkivpost för samma arkivnamn
- **AND** SHALL siffran vara identisk för samma arkiv
