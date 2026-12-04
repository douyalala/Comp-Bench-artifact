"""Render the instance-level three-set diagram."""
def draw(regions, output):
    centers = [(140,125,'#709ad1'),(250,125,'#e8ad66'),(195,210,'#80bba1')]
    names = ('mutation','configure','history')
    positions = [(0,194,354),(1,86,106),(2,302,106),(3,195,85),(4,195,267),
                 (5,132,185),(6,256,185),(7,195,148)]
    elements = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 390 380">',
                '<rect width="390" height="380" fill="white"/>']
    for x,y,color in centers:
        elements.append(f'<circle cx="{x}" cy="{y}" r="99" fill="{color}" fill-opacity=".55"/>')
    for mask,x,y in positions:
        key=tuple(n for i,n in enumerate(names) if mask & (1 << i))
        value=regions[key]
        elements.append(f'<text x="{x}" y="{y}" text-anchor="middle">{value:,}</text>')
    for x,y,label in [(73,24,'Mutation'),(315,24,'Configure'),(195,325,'History'),(194,374,'Outside all three')]:
        elements.append(f'<text x="{x}" y="{y}" text-anchor="middle">{label}</text>')
    output.write_text('\n'.join(elements+['</svg>']))
