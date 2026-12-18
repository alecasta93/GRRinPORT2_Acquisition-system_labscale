# GRRinPORT2 — acquisizione e controllo v1.1.5

Arduino UNO Q; quattro termocoppie Novus 4–20 mA su AI1, AI2, AI5, AI6; Modulino Thermo; quattro YL-69 su A0–A3; elettrovalvola comune Adafruit GPA1 (canale 1); pompa comune Gravity su D5, 12 sprinkler per quattro biopile. Elettrovalvola spostata dal canale 0 al canale 1; il vecchio canale resta scollegato.

## Novita v1.1.5

Leggi prima AGGIORNAMENTO-RAPIDO.md. Valvola su canale 1 (GPA1, OLATA bit 1), canale 0 comandato LOW. Rimosso il limite di 600 s da fasce, impulsi e firmware; restano consenso locale di 3 s, OFF programmato e interblocco aria/acqua. Ammesse fasce consecutive, con breve OFF di transizione. Pulsante Pausa rimescolamento: nessun campione acquisito o salvato durante l'intervento; entrambe le uscite in pausa; intervalli persistenti in UTC ed Excel Rimescolamenti. Fine pausa riabilita soltanto le letture: per i cicli serve Riprendi. Ripresa verificata degli errori brevi per entrambi i canali gia AUTO e ombreggiature aria/acqua conservate.

## Aggiornamento dell’app attuale

1. Ferma tutto dalla dashboard, attendi OFF e ferma l’app in App Lab. Spegni le alimentazioni degli attuatori per aggiornare.
2. Fai un backup dell’intera cartella dell’app a programma fermo, compresa `data` e gli eventuali file SQLite WAL. Il backup contiene credenziali: non condividerlo.
3. Estrai lo ZIP AGGIORNAMENTO e sostituisci tutti i file in `python`, `assets` e `sketch` nella stessa app. Includi `drive_sync.py`, `daily.py`, `moisture.py`, `journal.py` e `plotting.py`. `assets` resta nella radice, accanto a `python` e `sketch`.
4. Conserva `data`, il tuo `app.yaml` funzionante e l’accesso USB/RS485 già verificato. Non importare l’aggiornamento come nuova app. Non copiare file pyc o __pycache__.
5. Aggiorna anche lo sketch: dal rilascio 1.0.2 gli ON richiedono il comando firmware temporizzato. Il profilo mantiene le versioni esplicite delle librerie già previste; nessuna nuova dipendenza Python oltre a quelle della v1.0.2.
6. Premi Run e ricarica completamente il browser. Verifica v1.1.5, nuovi campioni, OFF e PAUSA. Dati precedenti, password, Telegram e parametri esistenti sono conservati. Acqua e aria funzionano soltanto a fasce orarie. Le sonde restano esclusivamente in ADC. Se la vecchia configurazione conteneva fasce aria/acqua incompatibili, vengono svuotate entrambe: reinseriscile; l’originale resta nella cronologia e nella chiave config_before_schedule_v112 del database controllo.sqlite3.
7. Solo dopo le verifiche riaccendi gli attuatori. Prova separatamente gli impulsi manuali, con circuito idraulico predisposto e acqua disponibile. Nessun controllo riparte automaticamente dopo un riavvio.

Lo ZIP APP-COMPLETA è importabile come nuova app: avrà dati separati e dovrà essere verificato l’accesso al convertitore USB/RS485 nel nuovo contenitore. Per mantenere i dati nel posto attuale, preferire AGGIORNAMENTO. La porta 7000 è già dichiarata dal Brick WebUI: non duplicarla in `ports`.

## Visualizzazione e dati

- Acquisizione nominale ogni 2 s; indicatori live circa ogni 2 s; grafici circa ogni 10 s; cache e proiezioni adattive fino a 800 punti per curva, con estremi e interruzioni reali preservati. Le esportazioni contengono tutti i campioni.
- Grafico temperature: T1–T4 e temperatura ambiente. Nessun calcolo di bulbo umido.
- Sezione umidità: quattro sonde sempre in ADC grezzi, senza conversioni o soglie operative. L’UR ambientale ha un grafico allineato nel tempo ma con scala e unità distinte. %UR e ADC non sono intercambiabili.
- Dati derivati: soltanto ΔT biopila − ambiente. Nessuna differenza di umidità e nessuna stima di evaporazione o asciugamento.
- Acqua e aria: valori cumulativi dal reset, totali e quota teorica di ¼ per biopila. Nessun grafico aggiuntivo dei volumi. Portate non configurate e periodi senza feedback rendono le stime parziali; litri zero non dimostrano dose fisica zero. La pressione aria resta un’annotazione e non determina la portata.
- I nuovi campioni registrano ADC e stato MONITORAGGIO_ADC; i campi storici %CC restano vuoti per i nuovi campioni. Eventuali vecchi valori e configurazioni di calibrazione sono conservati per compatibilità e non vengono usati da questa versione. I grafici delle sonde mostrano sempre ADC, anche selezionando sessioni precedenti. Excel include configurazioni senza credenziali e orari UTC e Europe/Rome.

## Irrigazione e aerazione a orari ON/OFF

In dashboard: Accedi → Fasce orarie e portate → Aggiungi fascia aria/acqua → ON e OFF → Salva parametri → Riprendi aria/acqua (o entrambe). Sono supportate più fasce giornaliere per uscita, fino a 144. Si ripetono ogni giorno in Europe/Rome. Il grafico e l'archivio rimangono in UTC: il fuso delle fasce è indicato separatamente nella dashboard.

Esempio puramente illustrativo, non dimensionamento della dose: acqua 09:00:00–09:00:10 e aria 09:01:00–09:01:30. Imposta gli orari reali solo dopo le tue verifiche di portata.

- Durata ON definita da orari diversi di ON e OFF, senza limite di 600 s. OFF precedente a ON attraversa mezzanotte; orari uguali sono ambigui e rifiutati. Anche gli impulsi manuali accettano durate intere positive senza il limite di 600 s.
- Gli orari sovrapposti, anche a mezzanotte e fra canali diversi, vengono rifiutati. Sono ammesse fasce consecutive; il firmware passa comunque per OFF prima di cambiare uscita o iniziare una nuova fascia. Aria e acqua non funzionano insieme.
- Dopo il Run entrambe le uscite sono in PAUSA. Riprendi attende il prossimo ON futuro: non avvia a metà di una fascia già iniziata e non recupera fasce perse.
- Ferma aria / Ferma acqua / Ferma tutto restano disponibili, con i rispettivi comandi di ripresa e gli impulsi manuali separati. Tutti i comandi richiedono autenticazione.
- Puoi modificare gli orari durante l'esecuzione. Se un'uscita è ON, la nuova configurazione viene applicata dopo la fine dell'impulso attuale e la conferma OFF; per arrestare subito premi STOP. Dopo l'applicazione si attendono gli ON futuri.
- Gli ADC non avviano, non arrestano e non inibiscono l'irrigazione. Assenza o valori estremi delle sonde sono solo diagnostica di monitoraggio: non generano allarmi di materiale troppo asciutto/bagnato. Restano gli avvisi di lettura mancante se Sonde materiale attese è abilitato.
- Gli errori brevi di comunicazione/driver attivano la verifica limitata di ripresa dei canali aria/acqua già AUTO. Guasti persistenti, registrazione o supervisione sospendono le uscite e richiedono ripresa operatore. Non sono comandi basati sull'umidità.
- Dopo un'interruzione di corrente, dati e impostazioni restano salvati, ma le uscite ripartono in PAUSA.

Associazione fissa per questo esperimento: B1/A0 sedimento TQ; B2/A1 zeolite 10% TS; B3/A2 hydrochar 2% TS; B4/A3 zeolite 10% TS + hydrochar 2% TS. Stessa posizione e profondità durante il monitoraggio. Nessuna curva del tentativo di calibrazione viene importata o forzata; un aumento ADC non è automaticamente una perdita d'acqua.

La portata acqua è la portata totale dei 12 sprinkler; i volumi totali sono suddivisi teoricamente per quattro biopile. La pressione aria è solo un'annotazione; il volume d'aria usa la portata ipotizzata configurata. Senza misure di portata sono stime, non misure dei fluidi.

Il riscontro MCU è elettrico: non misura portata reale, irrigazione uniforme, serbatoio vuoto, pressostato o valvola fisicamente bloccata. Le protezioni temporali richiedono firmware funzionante e non sostituiscono protezioni hardware.

## Sessioni ed Excel giornalieri

Dalla v1.1.5 le nuove sessioni corrispondono a giorni UTC: dalle 00:00 incluse alle 00:00 successive escluse, sempre 24 ore nel modello temporale del programma. UTC è il riferimento fisso GMT+00:00 e non cambia con l’ora legale. In Italia questo periodo inizia alle 01:00 in inverno e alle 02:00 in estate. Un riavvio nello stesso giorno riprende la stessa sessione giornaliera; il diverso `id_avvio` distingue i tempi monotoni che ripartono da zero. Le sessioni storiche delle versioni precedenti restano selezionabili.

Il cambio giorno non ferma acquisizione o controlli. Dopo almeno due minuti dalla mezzanotte UTC, un processo separato (a priorità ridotta dove consentito) genera:

`data/archivio_giornaliero/GRRinPORT2_Hydrochar_GG_MM_AAAA_UTC.xlsx`

Il file viene reso visibile soltanto quando completo. Sono presenti campioni integrali, tracce, eventi, configurazioni e metadati; un file JSON affiancato registra conteggi, estremi temporali e SHA-256. I nuovi giorni UTC durano 24 ore anche al cambio d’ora. I vecchi giorni `day_...` restano Europe/Rome, eventualmente di 23/25 ore: dati e file precedenti non vengono reinterpretati come UTC. Gli archivi locali già creati sono conservati con i loro nomi; su Drive anche i vecchi file hanno il prefisso Hydrochar e il suffisso EuropeRome. Giorni parziali e buchi non sono riempiti con dati inventati; il numero di campioni effettivi è quello registrato.

La sezione Excel giornalieri archiviati elenca e scarica i file dalla stessa dashboard, anche attraverso il tunnel. Il giorno corrente si scarica dai pulsanti CSV/Excel della sessione selezionata. Dopo uno spegnimento si recuperano al successivo avvio i giorni già conclusi presenti nel database; non si genera un file per un giorno senza campioni. L’archiviazione giornaliera riguarda le nuove sessioni: quelle precedenti restano scaricabili come prima.

Se l’export fallisce, i campioni restano nel database e viene ritentato. Dettagli in `data/archivio_export.log`. Il reset della dashboard cancella il database delle acquisizioni e i contatori, ma conserva gli Excel giornalieri già creati, configurazioni, credenziali e registro operativo. Gli Excel non sono eliminati automaticamente: monitorare lo spazio e organizzare copie esterne.

## Allarmi e Telegram

Gli avvisi operativi sono raggruppati in ACQUISIZIONE, SENSORI, TEMPERATURE, CONTROLLO e SERVIZI. I precedenti avvisi IRRIGAZIONE basati su %CC vengono chiusi: gli ADC non sono una misura calibrata d’umidità. Le cause comuni vengono raggruppate; i messaggi indicano gli elementi coinvolti e l’azione richiesta. Persistenze e isteresi evitano messaggi da singoli campioni; promemoria non più frequenti di un’ora.

Impulsi, riscontri ON/OFF, modifiche e ripristini brevi restano nel registro ma non generano un Telegram ciascuno. Anche brevi indisponibilità del servizio Telegram vengono registrate senza una raffica di notifiche al ritorno. Avvii, riepiloghi e allarmi di gruppo continuano a essere notificati. Le riprese automatiche verificate di aria e acqua sono registrate e conteggiate; le sospensioni non recuperabili restano visibili come incidente fino al comando operatore.

La lettura rimane pubblica a chi conosce il link; comandi e modifiche richiedono password. Il bot si configura con BotFather e associazione mediante codice come nella versione precedente. Token in `data/private.json`, mai nei normali Excel/CSV. Cloudflare resta opzionale e il link temporaneo può cambiare.

## Google Drive: copia automatica

La destinazione è la cartella Trial indicata dall’utente:
https://drive.google.com/drive/folders/1qJq92qrTHdmAti7mbb3Dd3-UMkgM5bkx

Il worker separato copia solo gli Excel finalizzati dell’archivio giornaliero. Verifica prima il SHA-256 locale rispetto ai metadati e, dopo l’invio, dimensione e MD5 del file restituito da Drive. La conferma è salvata in `data/drive_uploaded.json`; il riavvio verifica di nuovo i file remoti e non genera intenzionalmente una seconda copia identica. Una rigenerazione dello stesso giorno aggiorna quel file. Non si eliminano file locali o altri file su Drive, non si usa una sincronizzazione distruttiva e gli XLSX non vengono convertiti in Fogli Google.

Rete assente o errore di accesso mantengono i file localmente; i tentativi sono ripetuti con attesa crescente, separatamente dal controllo. Dalla dashboard si vedono stato, coda e ultima conferma, e l’operatore può mettere in pausa/riprendere gli invii. La destinazione è vincolata all’ID della cartella indicata anche se il profilo rclone contiene un’altra radice.

**Serve un consenso OAuth Google una tantum sulla UNO Q. L’accesso a Drive di questa chat non autorizza automaticamente la scheda.** Segui `AUTORIZZAZIONE_DRIVE.md`: si usa il browser del Mac mediante tunnel SSH, senza installare rclone sul Mac. Il setup installa rclone Linux ARM64 nella cartella dati, verificando SHA-256 ufficiale, senza sudo. Nessuna credenziale è inclusa nello ZIP. Token e profilo rimangono in `data/rclone.conf` con permessi privati e non sono restituiti dalle API o inclusi nei normali Excel.

L’invio è predisposto come abilitato, ma non parte senza strumento e consenso validi. Il primo upload reale richiede anche il diritto di scrittura sulla cartella. I test qui usano Drive simulato: il consenso e la verifica su Drive reale restano da eseguire sulla scheda.

Riferimenti: https://rclone.org/drive/ , https://rclone.org/remote_setup/ , https://rclone.org/commands/rclone_copyto/ .

## Riferimento temporale nei dati

`ricezione_utc` è sempre ISO 8601 con offset `+00:00`. `timestamp_unix_ms` identifica numericamente lo stesso istante. `ricezione_Europe_Rome` e `offset_Italia_min` mostrano separatamente l’ora italiana e se l’offset è +60 o +120 minuti. L’ora locale ripetuta a ottobre rimane quindi distinguibile. `tempo_monotono_da_avvio_ms` registra la durata monotona, indipendente dal cambio d’ora; `id_avvio` distingue i riavvii del contatore. Il vecchio campo `tempo_dispositivo_ms` è mantenuto per compatibilità e rappresenta il ciclo Python, non l’orologio del microcontrollore.

Il foglio Metadati specifica UTC/GMT+00:00, inizio incluso, fine esclusa, ore del giorno, passo nominale e il fuso delle fasce. Anche assi e date della dashboard sono mostrati in UTC. Le fasce di comando già impostate restano **Europe/Rome**, dichiarato nell’interfaccia, per non spostare di un’ora le attuazioni esistenti: rimangono le regole che evitano doppi avvii o recuperi al cambio d’ora. L’orologio Linux deve comunque essere corretto e sincronizzato: UTC elimina l’ambiguità dell’ora legale, non corregge un orologio errato; i salti dell’orologio restano segnalati dal controllo.

## Backup, password e collaudo

Per la password dimenticata: ad app ferma eliminare soltanto la chiave `admin_hash` dalla tabella `kv` di `data/controllo.sqlite3`; al Run successivo viene generata una nuova password. Non cancellare `data` o il database. Conserva il backup privato, comprendendo rclone.conf e drive_uploaded.json se presenti.

Chiudere browser o App Lab non ferma l’app sulla scheda. Abilita l’avvio automatico da App Lab se necessario; dopo un riavvio le uscite restano comunque PAUSA. Un normale powerbank non è automaticamente un UPS.

Vedi VERIFICHE-v1.1.5.txt per i test locali. Prima dell’automatico occorrono compilazione e prova sulla UNO Q, collaudo degli impulsi, controllo degli orari e di un cambio giorno reale. Verificare anche la stabilità 24–48 h con dashboard aperta/chiusa e finestre ampie. Il programma non è stato caricato sulla scheda dall’assistente e non è un sistema di sicurezza certificato.
