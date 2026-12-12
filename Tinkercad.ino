#include <Servo.h>
#include <Keypad.h>

Servo door;

char keys[4][4] = {
  {'1','2','3','A'},
  {'4','5','6','B'},
  {'7','8','9','C'},
  {'*','0','#','D'}
};

byte rows[] = {9,8,7,6};
byte cols[] = {5,4,3,2};

Keypad keypad = Keypad(makeKeymap(keys),rows,cols,4,4);

int green = 10, yellow = 11, red = 12;
int doorGreen = 13, doorRed = A1, buzzer = A3;

String pin = "0630";
String entered = "";
String command = "";

int state = 0, attempts = 0;
float temp = NAN;

bool hot = false, tamper = false;
bool sound = false, error = false;

unsigned long started = 0, lastRead = 0;

void setup(){
  Serial.begin(9600);

  for(int i=10; i<=13; i++)
    pinMode(i,OUTPUT);

  pinMode(doorRed,OUTPUT);
  pinMode(buzzer,OUTPUT);

  door.attach(A2);
  door.write(0);

  Serial.println("SYSTEM_READY");
}

void openDoor(){
  door.write(150);
  state = 1;
  started = millis();
  attempts = 0;
  entered = "";

  Serial.println("ACCESS_GRANTED");
}

void remote(String msg){
  int a = msg.indexOf(':');
  int b = msg.indexOf(':',a+1);

  if(a<0 || b<0) return;

  String action = msg.substring(0,a);
  String id = msg.substring(a+1,b);
  String result = "OK";

  if(action!="OPEN" && action!="LOCK") return;

  if(msg.substring(b+1)!=pin+"#"){
    result = "BAD_PIN";
  }
  else if(state==3 || state==4){
    result = "BLOCKED";
  }
  else if(action=="OPEN"){
    if(state==0)
      openDoor();
    else
      result = "BUSY";
  }
  else{
    door.write(0);
    state = 4;
    started = millis();
    entered = "";

    Serial.println("DOOR_LOCKED");
  }

  Serial.println("ACK:"+id+":"+result);
}

void loop(){

  if(state==1 && millis()-started>=3000){
    door.write(0);
    state = 0;
    Serial.println("DOOR_CLOSED");
  }

  if(state==2 && millis()-started>=3000)
    state = 0;

  if((state==3 || state==4) && millis()-started>=30000){

    if(state==3)
      Serial.println("SYSTEM_UNLOCKED");
    else
      Serial.println("DOOR_UNLOCKED");

    state = 0;
    attempts = 0;
    entered = "";
  }

  char key = keypad.getKey();

  if(key){
    Serial.print("KEY:");
    Serial.println(key);

    if(state==0){

      if(key=='*'){
        entered = "";
      }
      else if(key=='#'){

        if(entered.length()>0){

          if(entered==pin){
            openDoor();
          }
          else{
            attempts++;
            started = millis();
            state = 2;

            Serial.println("WRONG_PASSWORD");

            if(attempts>=3){
              state = 3;
              Serial.println("SYSTEM_LOCKED");
            }
          }

          entered = "";
        }
      }
      else if(key>='0' && key<='9'){
        if(entered.length()<5)
          entered += key;
      }
    }
    else{
      Serial.println("WAIT_OR_BLOCKED");
    }
  }

  while(Serial.available()){
    char c = Serial.read();

    if(c=='\n'){
      remote(command);
      command = "";
    }
    else if(c!='\r' && command.length()<80){
      command += c;
    }
  }

  int light = analogRead(A4);

  if(light>500 && !tamper){
    tamper = true;
    Serial.println("TAMPER_DETECTED");
  }

  if(light<450 && tamper){
    tamper = false;
    Serial.println("TAMPER_CLEARED");
  }

  if(millis()-lastRead>=2200){
    lastRead = millis();

    float voltage = analogRead(A0)*5.0/1023.0;
    temp = (voltage-0.5)*100;

    if(temp<-40 || temp>125)
      temp = NAN;

    if(!isnan(temp)){
      Serial.print("TEMP:");
      Serial.println(temp);
      error = false;

      if(temp>=30 && !hot)
        Serial.println("TEMP_HIGH");

      if(temp<30 && hot)
        Serial.println("TEMP_NORMAL");

      hot = temp>=30;
    }
    else if(!error){
      Serial.println("TEMP_ERROR");
      error = true;
    }

    Serial.print("LIGHT:");
    Serial.println(light);

    Serial.print("TAMPER:");
    Serial.println(tamper);

    Serial.print("STATE:");
    Serial.println(state);
  }

  digitalWrite(green,temp<=25);
  digitalWrite(yellow,temp>25 && temp<30);
  digitalWrite(red,temp>=30);

  bool denied = state==2 ||
    (state==3 && millis()-started<3000);

  digitalWrite(doorGreen,state==1);
  digitalWrite(doorRed,denied || state==4);

  bool alarm = hot || denied || tamper;

  if(alarm!=sound){
    if(alarm)
      tone(buzzer,1000);
    else
      noTone(buzzer);

    sound = alarm;
  }
}
