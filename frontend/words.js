// Random words for the composer. Odd, concrete words pull a model off its
// most likely answer. See ROADMAP "Random words".

const WORDS = `
abacus acorn adobe alcove alembic algae almanac amber anchor anvil apiary apricot aqueduct
arcade archive argon armada aspen atlas atrium attic aurora avalanche awning axle
badger bagpipe ballast bamboo banjo barnacle barometer basalt bassoon bayou beacon bellows
beeswax bicycle birch biscuit bison blizzard bobbin bog bonfire bonsai bramble brass
breadcrumb brine bristle brocade bronze buckle bunker buoy burlap buttress cabbage cactus
caldera camel candle canoe canyon caravan carbon cardigan carousel cartilage cashew cassette
cathedral cedar cellar chalk chamomile chandelier charcoal chimney chisel cicada cinder cinnamon
circuit citadel clarinet clay cleat clover cobalt cobweb cocoon comet compass conch
copper coral cork cornice cotton crater crayon cricket crochet crowbar crumb crypt
crystal cuckoo cumin cupola current cypress dagger damask dandelion delta denim dew
dial dirigible ditch dolphin dome domino dormouse dough dragonfly driftwood drizzle drum
dune dusk dynamo eave echo eclipse eel ember emerald enamel envelope equator
estuary ether fable falcon fathom feather felt fennel fern ferry fiddle fig
filament fjord flannel flask flint floodplain flute fog footbridge forge fossil foxglove
fresco fringe frost funnel furnace gable galaxy gallery garlic garnet gasket gazebo
gear geyser ginger glacier glaze glimmer glove gnat goblet gong gourd granite
grapevine gravel greenhouse griddle grotto gull gutter gypsum hammock harbour harp hatch
hawthorn hazel hearth hedge helix hemp heron hinge hive hollow honeycomb hopscotch
horizon hornet hourglass husk hyacinth iceberg igloo incense indigo ink inlet iris
iron island ivory ivy jackal jade jam jasmine jetty jigsaw juniper kayak
keel kelp kernel kettle keyhole kiln kite knapsack knot labyrinth lacquer ladder
lagoon lantern larch lark lattice lava lavender ledger lemon lentil lever lichen
lighthouse lilac limestone linen lintel loam locket locust loom lotus lullaby lumber
lynx magnet magpie mallet mangrove mantle maple marble marigold marsh mast meadow
meridian mesa meteor mica midge mildew millstone mineral mint mirage mitten moat
molasses monsoon moraine mortar mosaic moss moth mulberry mural mussel mustard myrrh
nacre nebula nectar needle nettle nickel nimbus noodle nook nutmeg oak oar
oasis obsidian ochre octave olive onyx opal orbit orchard organ origami osprey
otter oven oyster paddle pagoda pail palette pamphlet papaya paprika parabola parchment
parsnip pasture pebble pelican pendulum peony pepper periscope petal pewter piano pickle
pier pigment pine pinwheel piston pivot plank plaster plateau plum plume pocket
polder pollen pomegranate pontoon poplar porcelain porch prism pulley pumice pumpkin quarry
quartz quill quilt quince radish raft rafter rain raven reed reef resin
rhubarb ribbon ridge rind ripple rivet rook rope rosemary rudder rust rye
saddle saffron sage sail salt sandbar sapling satchel sawdust scaffold scallop scarab
schooner scythe seagrass sediment seesaw sequin shale shanty shingle shoal shutter sickle
sieve silo silt sinew siren skein skiff skylight slate sleet sluice smelt
snail snorkel soapstone socket sorrel spade spanner sparrow spigot spindle spire splinter
spool spruce squall stalactite starling steam steeple stencil stile stirrup stoat stork
stove strand straw stucco sundial swallow swamp sycamore tadpole tallow tambourine tangerine
tapestry tar tassel teak teapot tendril terrace thicket thimble thistle thunder thyme
tidepool timber tinder toadstool toboggan tongs topaz torch tortoise totem trapeze trellis
trowel truffle tuba tundra tunnel turbine turnip turquoise twig twine umber umbrella
urchin valve vane vapour varnish vellum velvet veranda vessel vine vinegar violet
volcano wagon walnut walrus wardrobe wasp waterwheel wax weasel weathervane wedge well
wharf wheat whelk whetstone whisk wicker willow winch windmill wisteria wombat woodpecker
wool wren yarn yarrow yeast yew yoke zenith zephyr zinc zither
`
  .split(/\s+/)
  .filter(Boolean);

// One word that is not in `taken`.
export function randomWord(taken = []) {
  const free = WORDS.filter((word) => !taken.includes(word));
  return free[Math.floor(Math.random() * free.length)];
}

// Per textarea: the text after the last press, and the words in its list.
const lists = new WeakMap();

// Add one random word to a textarea, leaving what is already typed.
// The first press adds "fish" on its own line. Each later press extends the list: "fish, sprout".
// An edit to the text ends the list. The next press starts a new one.
export function addRandomWords(input) {
  const list = lists.get(input);
  const text = input.value.replace(/\s+$/, "");
  let words;
  if (list && list.text === text) {
    words = [...list.words, randomWord(list.words)];
    input.value = `${text}, ${words.at(-1)}`;
  } else {
    words = [randomWord()];
    input.value = text ? `${text}\n\n${words[0]}` : words[0];
  }
  lists.set(input, { text: input.value, words });
  input.dispatchEvent(new Event("input", { bubbles: true }));
  input.focus();
}
