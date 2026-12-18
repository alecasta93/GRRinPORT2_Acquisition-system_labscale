#include <Arduino_Modulino.h>
#include <Arduino_RouterBridge.h>
#include <Wire.h>
#include <math.h>

// bit 0: aria (MCP23017 GPA1); bit 1: pompa (D5).
// Interblocco, consenso temporaneo e limite ON indipendenti da Python.
const uint8_t DRIVER = 0x20;
const int PUMP_PIN = D5;
const unsigned long LEASE_MS = 3000;
const uint8_t AIR_OUTPUT = 1u << 1; // morsetto 1; il canale 0 resta comandato LOW
bool samplingEnabled=true;
int samplingControl(int enabled) {
  if(enabled!=0 && enabled!=1)return -1;
  samplingEnabled=(enabled==1);return enabled;
}
const uint8_t SOIL_PINS[4] = {A0,A1,A2,A3};
ModulinoThermo thermo;
bool thermoReady=false, driverReady=false, armed=false;
int outputMask=0, armToken=0, expiredToken=0, expiredMask=0;
unsigned long leaseAt=0, risingAt=0, lastEnvironment=0, timedLimit=0;

// Codici diagnostici restituiti anche nelle risposte negative: nessun errore viene nascosto.
int lastDriverError=0,lastIoRegister=0;
int ioError(int code,int reg) {lastDriverError=code;lastIoRegister=reg;return -1000-code*256-reg;}
int driverError() {return -1000-lastDriverError*256-lastIoRegister;}
bool writeReg(uint8_t reg,uint8_t value) {
  for(int attempt=0;attempt<3;++attempt) {
    Wire1.beginTransmission(DRIVER);Wire1.write(reg);Wire1.write(value);
    if(Wire1.endTransmission()==0)return true;
    delay(2);
  }
  ioError(1,reg);return false;
}
int readReg(uint8_t reg) {
  for(int attempt=0;attempt<3;++attempt) {
    Wire1.beginTransmission(DRIVER);Wire1.write(reg);
    if(Wire1.endTransmission()==0 && Wire1.requestFrom(DRIVER,(uint8_t)1)==1)return Wire1.read();
    delay(2);
  }
  ioError(2,reg);return -1;
}
bool verifyDriver(uint8_t expected) {
  int output=readReg(0x14);
  if(output<0)return false;
  if(output!=expected){ioError(3,0x14);return false;}
  int direction=readReg(0x00);
  if(direction<0)return false;
  if(direction!=0){ioError(4,0x00);return false;}
  return true;
}
void stopBoth() {
  digitalWrite(PUMP_PIN,LOW);
  armed=false; armToken=0; outputMask=0; timedLimit=0;expiredToken=0;expiredMask=0;
  driverReady=writeReg(0x14,0) && writeReg(0x00,0) && verifyDriver(0);
}
void enforceLimits() {
  unsigned long now=millis();
  if (armed && (unsigned long)(now-leaseAt)>LEASE_MS) stopBoth();
  else if (armed && outputMask!=0 && timedLimit!=0 && (unsigned long)(now-risingAt)>=timedLimit) {
    int previousToken=armToken,previousMask=outputMask;
    stopBoth();expiredToken=previousToken;expiredMask=previousMask;
  }
}
int flags() {
  if (!driverReady) return driverError();
  return 8 | (armed?4:0) | outputMask;
}
int armControl(int token) {
  stopBoth();
  if(token<=0)return -1;
  if(!driverReady)return driverError();
  armToken=token;armed=true;leaseAt=millis();
  return flags();
}
int applyControl(int mask,int token,unsigned long onMs) {
  enforceLimits();
  if (mask==0 && token==0) { stopBoth();return flags(); }
  if (mask<0 || mask>2 || !armed || token!=armToken) {
    stopBoth();return -1;
  }
  // Impedisce anche il passaggio diretto da un attuatore all'altro senza OFF.
  if (outputMask!=0 && mask!=0 && outputMask!=mask) {stopBoth();return -1;}
  // Prima OFF sul canale non richiesto; solo poi eventuale ON.
  if (outputMask!=mask && !(mask&2)) digitalWrite(PUMP_PIN,LOW);
  uint8_t air=(mask&1)?AIR_OUTPUT:0;
  if ((outputMask!=mask && !writeReg(0x14,air)) || !verifyDriver(air)) {
    int failure=driverError();stopBoth();return failure;
  }
  if (outputMask!=mask) digitalWrite(PUMP_PIN,(mask&2)?HIGH:LOW);
  if (digitalRead(PUMP_PIN)!=((mask&2)?HIGH:LOW)) {int failure=ioError(5,0);stopBoth();return failure;}
  if (mask!=0 && mask!=outputMask) {risingAt=millis();timedLimit=onMs;}
  else if (mask!=0) {
    // Un rinnovo puo accorciare, mai prolungare, la durata del singolo ON.
    unsigned long elapsed=(unsigned long)(millis()-risingAt);
    if(timedLimit==0 && onMs>0) {risingAt=millis();timedLimit=onMs;}
    else if (onMs>0 && elapsed<timedLimit && onMs<timedLimit-elapsed) timedLimit=elapsed+onMs;
  }
  outputMask=mask;leaseAt=millis();
  return flags();
}
int commandControl(int mask,int token) {
  // Compatibilita per STOP e rifiuto esplicito di vecchi comandi ON senza durata.
  if (mask!=0) {stopBoth();return -1;}
  // A uscite gia OFF basta verificarle: non riscrivere quattro registri ogni 400 ms.
  if(armed || outputMask!=0 || !driverReady)stopBoth();
  else if(!verifyDriver(0)){int failure=driverError();stopBoth();return failure;}
  if(digitalRead(PUMP_PIN)!=LOW){int failure=ioError(5,0);stopBoth();return failure;}
  return flags();
}
int commandTimed(int mask,int token,int onMs) {
  if (mask<1 || mask>2 || (onMs<1 && onMs!=-1)) {stopBoth();return -1;}
  enforceLimits();
  // Bit 4: OFF per scadenza locale del comando, distinto da perdita del consenso.
  if (expiredToken>0 && token==expiredToken && mask==expiredMask) {
    int status=flags();return status<0?-1:status|16;
  }
  return applyControl(mask,token,onMs==-1?0:(unsigned long)onMs);
}
int readSoil(uint8_t pin) {
  analogRead(pin);unsigned long sum=0;
  for(int i=0;i<8;++i) sum+=analogRead(pin);
  return (sum+4)/8;
}
void setup() {
  digitalWrite(PUMP_PIN,LOW);pinMode(PUMP_PIN,OUTPUT);
  analogReadResolution(14);
  for(int i=0;i<4;++i) pinMode(SOIL_PINS[i],INPUT);
  Wire1.begin();stopBoth();
  Modulino.begin();Wire1.setClock(100000);thermoReady=thermo.begin();
  Bridge.begin();
  Bridge.provide_safe("control_arm",armControl);
  Bridge.provide_safe("control_command",commandControl);
  Bridge.provide_safe("control_timed",commandTimed);
  Bridge.provide_safe("control_sampling",samplingControl);
}
void loop() {
  enforceLimits();
  unsigned long now=millis();
  if (samplingEnabled && (unsigned long)(now-lastEnvironment)>=2000) {
    lastEnvironment=now;
    int soil[4];for(int i=0;i<4;++i)soil[i]=readSoil(SOIL_PINS[i]);
    Bridge.notify("record_soil",now,soil[0],soil[1],soil[2],soil[3]);
    if (!thermoReady)thermoReady=thermo.begin();
    float t=thermoReady?thermo.getTemperature():NAN;
    float h=thermoReady?thermo.getHumidity():NAN;
    bool valid=isfinite(t)&&isfinite(h)&&t>=-40&&t<=125&&h>=0&&h<=100;
    Bridge.notify("record_sample",now,valid?t:0.0f,valid?h:0.0f,valid);
    enforceLimits();
  }
  delay(5);
}
