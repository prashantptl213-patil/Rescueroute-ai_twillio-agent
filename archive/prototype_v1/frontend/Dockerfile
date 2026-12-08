FROM node:22-alpine
WORKDIR /app
COPY package.json .
RUN npm install
COPY app app
RUN npm run build
CMD ["npm","start","--","-H","0.0.0.0"]
