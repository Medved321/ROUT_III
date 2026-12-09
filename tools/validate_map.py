"""Валидатор секторной карты ROUT III"""

from shared.sector_map import SectorMap
import sys

def main():
    if len(sys.argv) < 2:
        print("Использование: python validate_map.py <путь_к_карте.mts>")
        sys.exit(1)
    
    path = sys.argv[1]
    
    try:
        with open(path, 'rb') as f:
            data = f.read()
        
        print(f'{'=' * 60}')
        print(f'ВАЛИДАЦИЯ КАРТЫ: {path}')
        print(f'{'=' * 60}')
        
        # Проверка через validate_bytes
        errors = SectorMap.validate_bytes(data)
        
        if errors:
            print('\n❌ НАЙДЕНЫ ОШИБКИ:')
            for i, error in enumerate(errors, 1):
                print(f'{i}. {error}')
        else:
            print('\n✅ КАРТА ВАЛИДИРОВАНА БЕЗ ОШИБОК!')
        
        # Печатаем статистику карты
        try:
            sm = SectorMap.from_mt1(data)
            print(f'\n📊 СТАТИСТИКА:')
            print(f'   Сектора: {len(sm.sectors)}')
            print(f'   Вершины: {len(sm.verts)}')
            print(f'   Линии: {len(sm.linedefs)}')
            print(f'   Страницы: {len(sm.sidedefs)}')
            print(f'   Сущности: {len(sm.things)}')
            
            # Ищем порталы
            portal_pairs = sm.portal_pairs()
            print(f'\n🚪 ПОРТАЛЫ:')
            if portal_pairs:
                for src, dst in portal_pairs.items():
                    print(f'   Линия {src} → Линия {dst}')
            else:
                print('   ⚠️  Нет парных порталов!')
                
        except Exception as e:
            print(f'\n❌ ОШИБКА ПАРСИНГА: {e}')
        
    except FileNotFoundError:
        print(f'❌ ФАЙЛ НЕ НАЙДЕН: {path}')
    except Exception as e:
        print(f'❌ ОШИБКА: {e}')

if __name__ == '__main__':
    main()
