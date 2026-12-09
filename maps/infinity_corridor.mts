# формат: ROUT III .mts v1 (sector format)
# Концепция: Бесконечный коридор с порталами
# Порталы соединяют противоположные концы уровня


; ------------------------------------------------------------------
; Секторные определения (сектора, стены, порталы)
; ------------------------------------------------------------------

; КОМНАТА 0 — Входной сектор (начало уровня)
SECTOR 0 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 0 V1=3 V2=4 FLAGS=0 SPECIAL=0 TAG=0 FRONT=1 BACK=2
LINEDEF 1 V1=5 V2=6 FLAGS=0 SPECIAL=0 TAG=0 FRONT=3 BACK=4

; КОМНАТА 1 — Верхний изгиб вправо
SECTOR 1 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 2 V1=7 V2=8 FLAGS=0 SPECIAL=8 TAG=1 FRONT=5 BACK=6  ; ПОРТАЛ ВНИЗ (парный с КОМНАТА 4)
LINEDEF 3 V1=9 V2=10 FLAGS=0 SPECIAL=0 TAG=0 FRONT=7 BACK=8

; КОМНАТА 2 — Верхний правый сектор
SECTOR 2 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 4 V1=11 V2=12 FLAGS=0 SPECIAL=8 TAG=3 FRONT=9 BACK=10 ; ПОРТАЛ ВЛЕВО (парный с КОМНАТА 3)
LINEDEF 5 V1=13 V2=14 FLAGS=0 SPECIAL=0 TAG=0 FRONT=11 BACK=12

; КОМНАТА 3 — Верхний левый сектор (тупик слева)
SECTOR 3 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 6 V1=15 V2=16 FLAGS=0 SPECIAL=8 TAG=3 FRONT=13 BACK=14 ; ПОРТАЛ ВПРАВО (парный с КОМНАТА 2)
LINEDEF 7 V1=17 V2=18 FLAGS=0 SPECIAL=0 TAG=0 FRONT=15 BACK=16

; КОМНАТА 4 — Нижний левый сектор (под Комната 1)
SECTOR 4 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 8 V1=19 V2=20 FLAGS=0 SPECIAL=8 TAG=2 FRONT=17 BACK=18 ; ПОРТАЛ ВВЕРХ (парный с КОМНАТА 1)
LINEDEF 9 V1=21 V2=22 FLAGS=0 SPECIAL=0 TAG=0 FRONT=19 BACK=20

; КОМНАТА 5 — Нижний правый сектор
SECTOR 5 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 10 V1=23 V2=24 FLAGS=0 SPECIAL=8 TAG=5 FRONT=21 BACK=22 ; ПОРТАЛ ВВЕРХ (парный с КОМНАТА 0)
LINEDEF 11 V1=25 V2=26 FLAGS=0 SPECIAL=0 TAG=0 FRONT=23 BACK=24

; КОМНАТА 6 — Правый нижний горизонтальный сектор
SECTOR 6 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 12 V1=27 V2=28 FLAGS=0 SPECIAL=8 TAG=6 FRONT=25 BACK=26 ; ПОРТАЛ ВПРАВО (парный с КОМНАТА 7)
LINEDEF 13 V1=29 V2=30 FLAGS=0 SPECIAL=0 TAG=0 FRONT=27 BACK=28

; КОМНАТА 7 — Правый крайний сектор (тупик справа)
SECTOR 7 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 14 V1=31 V2=32 FLAGS=0 SPECIAL=8 TAG=7 FRONT=29 BACK=30 ; ПОРТАЛ ВНИЗ (парный с КОМНАТА 8)
LINEDEF 15 V1=33 V2=34 FLAGS=0 SPECIAL=0 TAG=0 FRONT=31 BACK=32

; КОМНАТА 8 — Нижний правый тупик
SECTOR 8 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 16 V1=35 V2=36 FLAGS=0 SPECIAL=8 TAG=6 FRONT=33 BACK=34 ; ПОРТАЛ ВВЕРХ (парный с КОМНАТА 6)
LINEDEF 17 V1=37 V2=38 FLAGS=0 SPECIAL=0 TAG=0 FRONT=35 BACK=36

; КОМНАТА 9 — Нижний левый тупик (выход через портал!)
SECTOR 9 FLOOR_H=16 CEIL_H=128 LIGHT=160

LINEDEF 18 V1=39 V2=40 FLAGS=0 SPECIAL=8 TAG=1 FRONT=37 BACK=38 ; ПОРТАЛ ВПРАВО (парный с КОМНАТА 0)
LINEDEF 19 V1=41 V2=42 FLAGS=0 SPECIAL=0 TAG=0 FRONT=39 BACK=40

; ------------------------------------------------------------------
; Вершины (vertices) - координаты углов секторов
; ------------------------------------------------------------------

VERTEX 0 X=-384 Y=-256
VERTEX 1 X=0 Y=256
VERTEX 2 X=384 Y=256
VERTEX 3 X=-384 Y=256

VERTEX 4 X=0 Y=256
VERTEX 5 X=256 Y=128
VERTEX 6 X=384 Y=128
VERTEX 7 X=256 Y=-128

VERTEX 8 X=384 Y=128
VERTEX 9 X=128 Y=128
VERTEX 10 X=128 Y=-128
VERTEX 11 X=384 Y=-128

VERTEX 12 X=128 Y=-128
VERTEX 13 X=128 Y=-512
VERTEX 14 X=384 Y=-512
VERTEX 15 X=384 Y=-128

VERTEX 16 X=128 Y=-512
VERTEX 17 X=384 Y=-512
VERTEX 18 X=384 Y=-512
VERTEX 19 X=768 Y=-512

VERTEX 20 X=384 Y=-512
VERTEX 21 X=768 Y=-512
VERTEX 22 X=768 Y=-960
VERTEX 23 X=384 Y=-960

VERTEX 24 X=768 Y=-960
VERTEX 25 X=384 Y=-960
VERTEX 26 X=384 Y=-960
VERTEX 27 X=-128 Y=-960

; ------------------------------------------------------------------
; Страничные определения (sidedefs) - текстурные стороны стен
; ------------------------------------------------------------------

SIDESDEF 0 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=0
SIDESDEF 1 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=0
SIDESDEF 2 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=0

SIDESDEF 3 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=1
SIDESDEF 4 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=1

SIDESDEF 5 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=2
SIDESDEF 6 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=2

SIDESDEF 7 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=3
SIDESDEF 8 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=3

SIDESDEF 9 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=4
SIDESDEF 10 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=4

SIDESDEF 11 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=5
SIDESDEF 12 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=5

SIDESDEF 13 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=6
SIDESDEF 14 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=6

SIDESDEF 15 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=7
SIDESDEF 16 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=7

SIDESDEF 17 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=8
SIDESDEF 18 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=8

SIDESDEF 19 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=9
SIDESDEF 20 UPPER="-" MID="wall" LOWER="-" X_OFF=0 Y_OFF=0 SECTOR=9

; ------------------------------------------------------------------
; Сущности (entities) - игрок, враги, предметы
; ------------------------------------------------------------------

THING 0 TYPE="player1" X=-256 Y=128 ANGLE=0 Z=0

; Враги: Реенанты преследуют игрока по всему коридору
THING 1 TYPE="enemy:revenant" X=50 Y=64 ANGLE=0 Z=0 HP=100 STATE=0
THING 2 TYPE="enemy:revenant" X=100 Y=192 ANGLE=0 Z=0 HP=100 STATE=0
THING 3 TYPE="enemy:revenant" X=150 Y=288 ANGLE=0 Z=0 HP=100 STATE=0
THING 4 TYPE="enemy:revenant" X=200 Y=160 ANGLE=0 Z=0 HP=100 STATE=0
THING 5 TYPE="enemy:revenant" X=150 Y=-48 ANGLE=0 Z=0 HP=100 STATE=0
THING 6 TYPE="enemy:revenant" X=250 Y=-96 ANGLE=0 Z=0 HP=100 STATE=0
THING 7 TYPE="enemy:revenant" X=350 Y=-96 ANGLE=0 Z=0 HP=100 STATE=0
THING 8 TYPE="enemy:revenant" X=450 Y=-96 ANGLE=0 Z=0 HP=100 STATE=0
THING 9 TYPE="enemy:revenant" X=400 Y=-128 ANGLE=0 Z=0 HP=100 STATE=0
THING 10 TYPE="enemy:revenant" X=100 Y=-128 ANGLE=0 Z=0 HP=100 STATE=0

; Предметы: Медки для восстановления HP
THING 11 TYPE="item:med" X=75 Y=128 ANGLE=0 Z=0
THING 12 TYPE="item:med" X=125 Y=64 ANGLE=0 Z=0
THING 13 TYPE="item:med" X=175 Y=-192 ANGLE=0 Z=0

; Предметы: Маленькие медки для быстрых heals
THING 14 TYPE="item:med_small" X=50 Y=192 ANGLE=0 Z=0
THING 15 TYPE="item:med_small" X=100 Y=80 ANGLE=0 Z=0
THING 16 TYPE="item:med_small" X=150 Y=40 ANGLE=0 Z=0

; Предметы: Броня (зеленая) - рано для теста
THING 17 TYPE="item:armor_green" X=100 Y=-200 ANGLE=0 Z=0

; Ключи для секретов (опционально)
THING 18 TYPE="item:key_red" X=250 Y=-300 ANGLE=0 Z=0
