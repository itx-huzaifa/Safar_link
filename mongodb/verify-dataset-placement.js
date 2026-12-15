// Read each shard primary directly. Counts include physical orphan copies;
// the Python verifier separately reports owned/orphan counts through mongos.
const {topology, authenticated} = require("/opt/safarlink/mongodb/helpers.js");
const databaseName = process.env.MONGODB_DATABASE || "safarlink";
const result = [];
for (const shard of topology.shards) {
    const hosts = shard.members.map((member) => member + ":27017").join(",");
    const connection = new Mongo("mongodb://" + hosts + "/admin?replicaSet=" + shard.name + "&serverSelectionTimeoutMS=5000");
    authenticated(connection.getDB("admin").auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
    const database = connection.getDB(databaseName);
    const collections = {};
    for (const name of topology.collections) {
        const counts = {};
        for (const region of topology.shards.map((item) => item.zone)) {
            counts[region] = database.getCollection(name).countDocuments({region});
        }
        collections[name] = counts;
    }
    result.push({shardId: shard.shardId, zone: shard.zone, collections});
}
print(JSON.stringify({observedAt: new Date().toISOString(), primaryPhysicalCounts: result}));
