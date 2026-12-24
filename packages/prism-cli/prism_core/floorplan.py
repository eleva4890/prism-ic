"""Check the integer-micrometre L1 placement contract, not physical DRC."""
from .canonical import fields


def validate_floorplan(plan, allocations):
    fields(plan, {'schema', 'die_um', 'regions_um'}, 'floorplan')
    if plan['schema'] != 'prism.floorplan/v1':
        raise ValueError('unsupported floorplan schema')
    regions = plan['regions_um']
    fields(regions, allocations, 'floorplan regions')

    def coordinates(values, count):
        if (not isinstance(values, list) or len(values) != count
                or any(type(v) is not int or not 0 <= v < 2**53 for v in values)):
            raise ValueError('invalid floorplan coordinates')
        return values

    width, height = coordinates(plan['die_um'], 2)
    occupied: list[tuple[int, int, int, int]] = []
    for key in sorted(regions):
        x, y, w, h = coordinates(regions[key], 4)
        if x + w > width or y + h > height or w * h < allocations[key]['area_um2']:
            raise ValueError(f'out of bounds or too small: {key}')
        if any(x < right and left < x + w and y < top and bottom < y + h
               for left, bottom, right, top in occupied):
            raise ValueError(f'overlapping region: {key}')
        occupied.append((x, y, x + w, y + h))
