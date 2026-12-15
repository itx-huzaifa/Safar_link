// Localhost bootstrap or authenticated rerun; never reset an existing password.
const {check, worked} = require("/opt/safarlink/mongodb/helpers.js");
const admin = db.getSiblingDB("admin");
const deadline = Date.now() + 120000;
while (admin.runCommand({hello: 1}).isWritablePrimary !== true) {
    check(Date.now() < deadline, "No writable primary or router within 120 seconds");
    sleep(500);
}
let authenticated = false;
try {
    const result = admin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD);
    authenticated = result === 1 || (result && result.ok === 1);
} catch (error) {
    check(error.code === 18, "Administrative authentication failed");
}
if (!authenticated) {
    worked(admin.runCommand({
        createUser: process.env.MONGO_ROOT_USERNAME,
        pwd: process.env.MONGO_ROOT_PASSWORD,
        roles: [{role: "root", db: "admin"}],
        writeConcern: {w: "majority", wtimeout: 30000}
    }));
}
print(JSON.stringify({adminReady: true}));
