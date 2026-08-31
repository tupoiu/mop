### Roadmap

This document explains what I'd like to add to the project.

See also [rough edges](scripts/ROUGH_EDGES.md) — a claude generated list of rough edges for the viewer.

### New work types
 - Visualisations of code (maybe the output can be a png of a fixed dimension)
   - "Write a python program which generates a 256x256 numpy array of floats. This will be validated on output (you can validate it with `python validate_output.py`). That array will be rendered as a greyscale image of floats. You can make something beatiful, trust me. Your output should be a python script of less than 100 lines which just depends on numpy.".
 - Website (or idea for website?). 
    - If I had infinite credits, I'd do whole webapps with the taste metric being how well it makes other agents able to complete a task. For example, you could make it build a company ethics research tool and continually build prototypes of research tools (which could be quite restricted in size) with a "red team" agent finding out whether any of the findings are false or not completely justified
 - ASCII Art
 - jj diff viewer/editor (for jj commit -i) - if you could make a harness that made it easy to test in a few situations you might be able to iterate this

### Better archivist

The archivist is pretty simple right now, which works for a small index where the archive is readable end-to-end. For bigger projects, you might want an index by type (a bit like a glossary). I wonder if there are other things in the dictionary/archiving tradition which could be worth stealing here...

### Multiple different authors
Multiple authors with different charters - both exposed to each others' work. I guess that this would create some kind of competitive or cross pollination dynamics which would be interesting.

### Authors seeded by randomness
The author could be seeded by the zeitgeist, the archivist's output, and have a bit of randomness thrown in. One way of doing this is just adding a virtual "seed.md" in the zeitgeist shown to each author containing a list of random words. You could also corrupt the text in the zeitgeist by swapping or erasing random parts. Maybe you'd get built in redundancy if you did this.

### Multiple authors working in parallel
Partly enabled by the "seeded by randomness" idea. If you had 2 authors with different seeds but with the same rest of the zeitgeist, you could make them work in parallel and produce more work quicker. It's possible more output would get you better results.
