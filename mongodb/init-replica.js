// Initiate only on a seed member's localhost; preserve existing replica identity.
const {topology, check, worked} = require("/opt/safarlink/mongodb/helpers.js");
const expected = topology.shards.find((set) => set.name === process.env.REPLICA_SET);
check(expected, "Unknown replica set");
const hello = db.adminCommand({hello: 1});
check(!hello.setName || hello.setName === expected.name, "Replica set name mismatch");
if (!hello.setName) {
    const config = {
        _id: expected.name,
        members: expected.members.map((host, index) => ({_id: index, host: host + ":27017"}))
    };
    if (expected.configServer) config.configsvr = true;
    worked(rs.initiate(config));
}
print(JSON.stringify({replicaSet: expected.name, initiated: true}));
