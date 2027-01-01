const assert = require("assert");
const voice = require("../app/static/ai-voice.js");

assert.strictEqual(voice.stripMarkdown("**Cena** z [RCN](https://example.test)"), "Cena z RCN");
assert.strictEqual(
  voice.speakableText("Działka ma 1200 m², cena 80 zł/m², las 1 km, droga 3,7 km, MPZP, RCN, S7 i GESUT."),
  "Działka ma 1200 metrów kwadratowych, cena 80 złotych za metr kwadratowy, las 1 kilometr, droga 3,7 kilometra, em pe zet pe, er ce en, es siedem i gesut.",
);
assert.strictEqual(voice.speakableText("**2 km**"), "2 kilometry");
assert.strictEqual(voice.speakableText("5 km"), "5 kilometrów");
console.log("ai-voice ok");
