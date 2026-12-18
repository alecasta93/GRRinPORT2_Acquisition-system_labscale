# Collegare UNO Q alla cartella Google Drive

Destinazione già impostata nel programma:
https://drive.google.com/drive/folders/1qJq92qrTHdmAti7mbb3Dd3-UMkgM5bkx

Il consenso è necessario una sola volta, salvo revoca/scadenza dei permessi. L’account autorizzato deve poter scrivere nella cartella. L’accesso Google dal Mac e l’accesso del connettore della chat non trasferiscono credenziali alla UNO Q.

## 1. Aggiorna e ferma l’app

Installa prima i file della v1.1.1 nella tua app, come da README. Conserva data e app.yaml. Ferma l’app e spegni le alimentazioni degli attuatori per questa configurazione. Il file python/drive_sync.py deve essere presente sulla scheda.

## 2. Dal Terminale del Mac apri SSH con la porta OAuth inoltrata

```sh
ssh -o ExitOnForwardFailure=yes -L 127.0.0.1:53682:127.0.0.1:53682 arduino@Biopiles.local
```

Se Biopiles.local non si risolve, sostituiscilo con l’IP corrente indicato da App Lab. Lascia questo terminale aperto durante il consenso. Il prompt deve essere arduino@Biopiles, non quello del Mac.

## 3. Vai nella cartella della tua app ed esegui il setup

Per vedere i nomi delle app:

```sh
ls "$HOME/ArduinoApps"
```

Nel comando successivo sostituisci NOME_APP con il nome effettivo della cartella dell’app che stai aggiornando:

```sh
cd "$HOME/ArduinoApps/NOME_APP"
python3 python/drive_sync.py setup data
```

Il setup usa un rclone già disponibile oppure scarica la versione ufficiale Linux ARM64, verifica lo SHA-256 e la installa in data/bin. Non richiede sudo né rclone sul Mac. Richiede spazio e accesso HTTPS ai siti ufficiali rclone e Google. Se il checksum ufficiale non è disponibile o non coincide, l’installazione si interrompe.

Il comando crea il profilo grrinport nel solo file data/rclone.conf, con destinazione fissa alla cartella indicata. Non include credenziali precompilate.

## 4. Completa il consenso nel browser del Mac

Durante il setup comparirà un link simile a:

`http://127.0.0.1:53682/auth?state=...`

Apri **il link esatto mostrato dal tuo terminale** nel browser del Mac. Accedi all’account Google che può scrivere nella cartella e completa il consenso a rclone. Il tunnel SSH riporta la risposta alla UNO Q. Il tool può chiedere autorizzazioni Drive più ampie di una sola cartella; il codice dell’app vincola le copie alla destinazione specificata.

Attendi il messaggio Autorizzazione salvata nel terminale. Lo script verifica anche di poter leggere la cartella; il primo Excel inviato e verificato confermerà il diritto di scrittura. Se Google blocca il consenso o richiede l’amministratore del dominio, risolvi quel requisito con il gestore dell’account: il programma conserverà i file locali.

Non serve comunicare password Google alla chat o all’app. data/rclone.conf contiene i token: conservalo privato, non pubblicarlo e non includerlo in ZIP condivisi. Il setup usa --no-output per evitare di stampare il profilo finale con i token.

## 5. Riavvia l’app e controlla la dashboard

Premi Run in App Lab. Nella sezione Copia automatica Google Drive trovi:

- stato di autorizzazione/invio;
- numero di file da verificare/inviare;
- ultima copia confermata;
- pulsanti operatore per mettere in pausa e riabilitare gli invii.

La prima scansione può richiedere fino a un minuto. Vengono inviati gli Excel giornalieri completati, non il giorno UTC ancora in corso. Se non ci sono giorni completati, la coda può essere vuota senza che sia avvenuto un upload. Dopo ogni copia il programma legge di nuovo la dimensione e l’MD5 del file su Drive; solo dopo aggiorna il registro locale.

Apri la cartella Drive e controlla un file reale del giorno atteso. Esempio: GRRinPORT2_Hydrochar_03_12_2026_UTC.xlsx. Rimane scaricabile anche dalla dashboard e presente sulla scheda.

## Rete assente, riavvio e credenziali revocate

Gli invii vengono ritentati automaticamente con attesa crescente. Non vengono eliminati dati locali o altri file della cartella. Il registro data/drive_uploaded.json evita nuove copie identiche e consente una nuova verifica dei file dopo il riavvio. Se un file finale viene rigenerato, la copia dello stesso nome viene aggiornata.

Se il consenso viene revocato, mettere gli invii in pausa e riconfigurare il profilo locale con rclone; non cancellare database delle acquisizioni o cartella degli Excel. La pausa degli invii non ferma acquisizione, controllo o archiviazione locale.

Riferimenti ufficiali: https://rclone.org/remote_setup/#configuring-using-ssh-tunnel e https://rclone.org/drive/ .
