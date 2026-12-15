## Purpose

Beskriver hur insamlingen av lagringsmätningar härleder Borg-raderna ur den
gemensamma arkivcachen: när en arkivsiffra är `measured` respektive
`estimated`, och att en oförändrad uppskattning inte skapar en ny historikrad
varje svep.

## Requirements

### Requirement: Per-minion-mätningen läser arkivcachen

En minions `borg_container`- och `borg_db`-rader SHALL härledas ur den
gemensamma arkivcachen. Ett arkiv som finns i cachen SHALL ge en rad med
uppmätt storlek och läget `measured`. Fallbacken — repositorytoten delad
jämnt över subjekten — SHALL bara användas för arkiv som saknas i cachen,
och raden ska då vara `estimated`.

#### Scenario: Arkivet finns i cachen

- **WHEN** minionens arkiv har mätts av värdjobbet
- **THEN** SHALL mätraden ha den uppmätta storleken
- **AND** SHALL raden ha `method='measured'`
- **AND** SHALL två arkiv av samma container inte bära samma tal om deras
  storlek skiljer sig

#### Scenario: Arkivet saknas i cachen

- **WHEN** minionens arkiv inte har mätts
- **THEN** SHALL raden använda fallbacken och ha `method='estimated'`

### Requirement: En mätning skriver inte en rad per arkiv varje svep

En insamling SHALL inte skapa nya historikrader för arkiv vars uppmätta värde
och läge är oförändrat sedan förra svepet.

#### Scenario: Oförändrat uppskattat värde

- **WHEN** ett arkiv saknas i cachen och delningstalet är detsamma som förra
  svepet
- **THEN** SHALL ingen ny historikrad skapas för arkivet
- **AND** SHALL mätningens tidsstämpling uppdateras på den befintliga raden
