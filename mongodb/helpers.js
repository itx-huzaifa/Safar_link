// Small Node-compatible checks: avoid relying on legacy mongo-shell assertions.
const fs = require("fs");
const topology = JSON.parse(fs.readFileSync("/opt/safarlink/mongodb/topology.json", "utf8"));
function check(condition, message) {
    if (!condition) throw new Error(message);
}
function worked(result) {
    check(result && result.ok === 1, "MongoDB command failed: " + (result.codeName || "unknown"));
}
function authenticated(result) {
    check(result === 1 || (result && result.ok === 1), "Administrative authentication failed");
}
module.exports = {topology, check, worked, authenticated};
