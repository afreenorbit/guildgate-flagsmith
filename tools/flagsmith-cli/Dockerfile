# The official Flagsmith CLI (v2, Linux build from npm) in a container, for machines
# where the native binary can't run (e.g. Windows with Application Control).
FROM node:22-alpine
RUN npm install -g @flagsmith/cli@2.0.0 && flagsmith --version
ENTRYPOINT ["flagsmith"]
